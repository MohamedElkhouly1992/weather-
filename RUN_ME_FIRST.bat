@echo off
python -m pip install -r requirements.txt
python generate_new_mansoura_weather.py --config config_new_mansoura_weather.json --output_dir New_Mansoura_weather_2020_2024
pause
