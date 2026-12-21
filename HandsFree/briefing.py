"""BillyBob's morning briefing: time, home weather (Open-Meteo, free, no key) and Etsy sales.
Returns plain facts; BillyBob turns them into two or three spoken sentences.
"""
import re
import time

import requests

import etsy

from settings import S

LAT, LON, PLACE = S["home"]["lat"], S["home"]["lon"], S["home"]["name"]

TRIGGER = re.compile(r"\b(good morning|morning briefing|briefing|brief me|what'?s (going on|happening|the plan) today|"
                     r"give me (an|the|my) (update|rundown|briefing)|catch me up)\b", re.I)

WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "freezing fog",
       51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
       61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
       71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "rain showers", 81: "rain showers",
       82: "heavy rain showers", 85: "snow showers", 86: "heavy snow showers", 95: "thunderstorms",
       96: "thunderstorms with hail", 99: "thunderstorms with hail"}


def weather():
    r = requests.get("https://api.open-meteo.com/v1/forecast", timeout=15, params={
        "latitude": LAT, "longitude": LON,
        "current": "temperature_2m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
        "temperature_unit": "fahrenheit", "timezone": "America/New_York", "forecast_days": 1})
    r.raise_for_status()
    j = r.json()
    cur, day = j["current"], j["daily"]
    return (f"Weather in {PLACE}: now {round(cur['temperature_2m'])}F and {WMO.get(cur['weather_code'], 'unsettled')}; "
            f"today {WMO.get(day['weather_code'][0], 'mixed')}, high {round(day['temperature_2m_max'][0])}F, "
            f"low {round(day['temperature_2m_min'][0])}F, {day['precipitation_probability_max'][0]}% chance of precipitation.")


def shop():
    if not etsy.connected():
        return "Etsy: not connected."
    y, t = etsy.sales("yesterday"), etsy.sales("today")
    return (f"Etsy shop {etsy._get('shop_name')}: yesterday {y['orders']} order(s), {y['revenue']:.2f} {y['currency']}; "
            f"today so far {t['orders']} order(s), {t['revenue']:.2f} {t['currency']}.")


def facts():
    parts = [time.strftime("It is %A, %B %d, %I:%M %p.").replace(" 0", " ")]
    for name, fn in (("weather", weather), ("Etsy", shop)):
        try:
            parts.append(fn())
        except Exception as e:
            parts.append(f"{name}: couldn't be reached just now ({type(e).__name__}).")
    return " ".join(parts)


if __name__ == "__main__":
    print(facts())
