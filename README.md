# New Mansoura Weather Generator — 2020 to 2024

This bundle downloads historical hourly weather data for New Mansoura, Egypt, using the NASA POWER Hourly API and creates files ready for HVAC v3/v3.1 workflows.

## Outputs generated after running

Inside `New_Mansoura_weather_2020_2024/`:

- `New_Mansoura_NASA_POWER_2020_2024_hourly_weather.csv`
- `New_Mansoura_NASA_POWER_2020_2024_daily_weather_for_HVAC_v31.csv`
- `epw_by_year/New_Mansoura_NASA_POWER_2020_no_leap.epw`
- `epw_by_year/New_Mansoura_NASA_POWER_2021_no_leap.epw`
- `epw_by_year/New_Mansoura_NASA_POWER_2022_no_leap.epw`
- `epw_by_year/New_Mansoura_NASA_POWER_2023_no_leap.epw`
- `epw_by_year/New_Mansoura_NASA_POWER_2024_no_leap.epw`
- `NASA_POWER_request_urls.txt`
- `New_Mansoura_weather_generation_report.md`
- `manifest.json`

## Why one EPW per year?

EnergyPlus/DesignBuilder EPW workflows normally expect one weather year per EPW file. The multi-year weather driver is therefore provided as CSV, while EPW files are written separately for each year.

The hourly CSV keeps leap days for 2020 and 2024. The EPW files drop Feb 29 by default to keep 8760 rows per year.

## Run locally

```bash
pip install -r requirements.txt
python generate_new_mansoura_weather.py --config config_new_mansoura_weather.json --output_dir New_Mansoura_weather_2020_2024
```

## Windows

Double-click:

```text
RUN_ME_FIRST.bat
```

## Merge daily weather with your HVAC v3/v3.1 driver

```bash
python hvac_v31_weather_adapter.py \
  --driver_csv operational_schedule_enhanced.csv \
  --weather_daily_csv New_Mansoura_weather_2020_2024/New_Mansoura_NASA_POWER_2020_2024_daily_weather_for_HVAC_v31.csv \
  --output_csv hvac_v31_driver_with_new_mansoura_weather.csv
```

## Coordinates used

Default coordinates are approximate New Mansoura City coordinates:

- Latitude: 31.4797
- Longitude: 31.4327

You can override them:

```bash
python generate_new_mansoura_weather.py --lat 31.4897 --lon 31.4086
```

## Scientific limitations

1. NASA POWER is a gridded satellite/reanalysis product, not on-site measured weather.
2. For strict calibration against DesignBuilder, DesignBuilder and the core solver must use the same weather basis.
3. EPW fields not available from NASA POWER are filled with missing codes or simple defaults.
4. If a journal reviewer asks for weather provenance, report: source, coordinates, period, time standard, and whether leap days were removed.

## Recommended use in HVAC v3.1

Use the daily CSV as the weather driver for:

- outdoor dry-bulb temperature
- humidity
- wind speed
- solar radiation
- CDD/HDD mode weights
- heating/cooling seasonal transition

Do not use only annual averages. Daily MAPE and CVRMSE are sensitive to weather-day alignment and seasonal mode logic.
