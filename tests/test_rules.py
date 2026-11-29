"""Run:  python3 -m unittest discover tests"""
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import rules  # noqa: E402
import sources  # noqa: E402

TH = json.loads((Path(__file__).resolve().parent.parent / "config" / "thresholds.json").read_text())
TZ = ZoneInfo("Australia/Melbourne")
LAT, LON = -37.775, 144.892
NO_WARNINGS = {"flood": [], "flood_watch": [], "thunderstorm": [], "severe_weather": []}
QUIET_GAUGES = [{"role": "keilor", "name": "Keilor", "level_m": 0.4, "rise_m_per_hr": 0.0}]


def hour(**kw):
    base = {"wind": 5, "gust": 8, "temp": 15, "rain": 0, "cape": 0, "visibility": 20000, "code": 1}
    return base | kw


def speed(kmh, river=None):
    """One flow_model row with the given speed (km/h, positive = out)."""
    river = kmh if river is None else river
    return {"speed_kmh": kmh, "river_kmh": river, "tide_kmh": kmh - river, "flow_m3s": 20.0, "poyntons_m": 0.1}


def at_level(m, kmh=0.4):
    """A calm flow row with the water at Poyntons at m metres (gauge datum)."""
    return speed(kmh) | {"poyntons_m": m}


CALM_FLOW = [speed(0.2), speed(0.4)]
FAST_FLOW = [speed(0.7)]  # yellow (0.5 up to under 1.0 km/h)


def flow(rows=CALM_FLOW, gauges=QUIET_GAUGES, warnings=NO_WARNINGS, watch_applies=True, upstream_applies=True):
    return rules.eval_flow(rows, gauges, warnings, TH, watch_applies, upstream_applies=upstream_applies)


def session(hours, *, morning=True, flow_rows=CALM_FLOW, warnings=NO_WARNINGS, day_text=""):
    start = datetime(2026, 10, 10, 5, 30, tzinfo=TZ) if morning else datetime(2026, 10, 10, 18, 0, tzinfo=TZ)
    end = datetime(2026, 10, 10, 7, 0, tzinfo=TZ) if morning else datetime(2026, 10, 10, 20, 0, tzinfo=TZ)
    # Daytime variant (no darkness) for isolating other rules.
    if morning == "day":
        start, end = datetime(2026, 10, 10, 10, 0, tzinfo=TZ), datetime(2026, 10, 10, 11, 30, tzinfo=TZ)
    return rules.evaluate_session(start=start, end=end, is_morning=bool(morning), hours=hours, day_text=day_text,
                                  warnings=warnings, flow=flow(flow_rows, warnings=warnings),
                                  tide=rules.eval_tide(flow_rows, TH), lat=LAT, lon=LON, th=TH, now=start)


class Single(unittest.TestCase):
    def test_calm_daytime_is_green(self):
        r = session([hour()] * 3, morning="day")
        self.assertEqual(r["overall"], "green", r)

    def test_wind_bands(self):
        self.assertEqual(rules.eval_wind([hour(wind=29)], TH)["level"], "green")
        self.assertEqual(rules.eval_wind([hour(wind=30)], TH)["level"], "amber")
        self.assertEqual(rules.eval_wind([hour(wind=35)], TH)["level"], "amber")
        self.assertEqual(rules.eval_wind([hour(wind=60)], TH)["level"], "amber")
        self.assertEqual(rules.eval_wind([hour(wind=61)], TH)["level"], "red")

    def test_colour_follows_displayed_number(self):
        f = rules.eval_wind([hour(wind=29.6)], TH)
        self.assertEqual((f["value"], f["level"]), ("30 km/h", "amber"))
        f = rules.eval_rain([hour(rain=0.04)], TH)
        self.assertEqual((f["value"], f["level"]), ("Dry", "green"))
        f = rules.eval_rain([hour(rain=0.06)], TH)
        self.assertEqual((f["value"], f["level"]), ("Drizzle", "green"))
        f = rules.eval_rain([hour(rain=0.46)], TH)
        self.assertEqual((f["value"], f["level"]), ("Rain", "amber"))  # 0.5 in the details
        f = rules.eval_rain([hour(rain=2.46)], TH)
        self.assertEqual((f["value"], f["level"]), ("Heavy", "amber"))

    def test_rain_words(self):
        cases = [(0, "Dry", "green"), (0.3, "Drizzle", "green"), (0.4, "Drizzle", "green"),
                 (0.5, "Rain", "amber"), (0.7, "Rain", "amber"), (2.4, "Rain", "amber"),
                 (2.5, "Heavy", "amber"), (8, "Heavy", "amber")]
        for mm, word, level in cases:
            f = rules.eval_rain([hour(rain=0), hour(rain=mm)], TH)  # wettest hour decides
            self.assertEqual((f["value"], f["level"]), (word, level), mm)
        self.assertIn("raincoat", rules.eval_rain([hour(rain=0.7)], TH)["reasons"][0])
        self.assertIn("row through", rules.eval_rain([hour(rain=0.2)], TH)["reasons"][0])

    def test_wind_direction_from_windiest_hour(self):
        f = rules.eval_wind([hour(wind=10, wind_dir=90), hour(wind=20, wind_dir=350)], TH)
        self.assertEqual(f["wind_from_deg"], 350)
        self.assertIsNone(rules.eval_wind([hour(wind=10)], TH)["wind_from_deg"])

    def test_visibility_bands(self):
        lv = lambda m: rules.eval_visibility([hour(visibility=m)], "", False, TH)
        self.assertEqual(lv(1600)["level"], "green")
        self.assertEqual(lv(1590)["level"], "amber")
        self.assertEqual(lv(190)["level"], "amber")
        self.assertEqual(lv(50)["level"], "amber")  # never red: the forecast is often wrong about fog
        self.assertEqual(lv(1594)["value"], "1,590 m")
        self.assertEqual(lv(4300)["value"], "4.3 km")

    def test_fog_forecast_with_good_visibility_stays_green(self):
        f = rules.eval_visibility([hour(code=45)], "Fog early.", True, TH)
        self.assertEqual(f["level"], "green")
        self.assertIn("BOM forecast mentions fog", f["reasons"])

    def test_fog_forecast_without_visibility_is_amber(self):
        f = rules.eval_visibility([hour(visibility=None, code=45)], "", False, TH)
        self.assertEqual(f["level"], "amber")

    def test_heat_and_cold(self):
        self.assertEqual(rules.eval_temp([hour(temp=42)], TH)["level"], "red")
        self.assertEqual(rules.eval_temp([hour(temp=41)], TH)["level"], "amber")
        self.assertEqual(rules.eval_temp([hour(temp=32)], TH)["level"], "amber")
        self.assertEqual(rules.eval_temp([hour(temp=31)], TH)["level"], "green")
        self.assertEqual(rules.eval_temp([hour(temp=9)], TH)["level"], "amber")
        self.assertEqual(rules.eval_temp([hour(temp=10)], TH)["level"], "green")

    def test_dark_alone_is_just_a_lights_note(self):
        r = session([hour()] * 3, morning=True)
        self.assertNotIn("darkness", r["factors"])
        self.assertEqual(r["overall"], "green", r)
        self.assertTrue(r["lights"]["needed"])
        self.assertRegex(r["lights"]["short"], r"^Lights to 6:\d\dam$")

    def test_daylight_session_needs_no_lights(self):
        r = session([hour()] * 3, morning="day")
        self.assertFalse(r["lights"]["needed"])
        self.assertEqual(r["lights"]["short"], "")

    def test_flow_speed_bands(self):
        self.assertEqual(flow([speed(0.44)])["level"], "green")   # shows 0.4 km/h
        self.assertEqual(flow([speed(0.46)])["level"], "amber")   # shows 0.5 km/h
        self.assertEqual(flow([speed(0.94)])["level"], "amber")   # shows 0.9 km/h
        self.assertEqual(flow([speed(0.96)])["level"], "red")     # shows 1.0 km/h
        self.assertEqual(flow([speed(2.0)])["level"], "red")

    def test_flow_judged_on_fastest_either_way(self):
        f = flow([speed(0.3), speed(-0.7, river=0.3), speed(0.5)])
        self.assertEqual(f["level"], "amber")
        self.assertEqual(f["value"], "0.7 km/h")
        self.assertIn("0.7 km/h in", f["reasons"][0])
        self.assertEqual(f["direction"], "in")
        self.assertEqual(flow([speed(0.4)])["direction"], "out")
        self.assertIsNone(flow([])["direction"])

    def test_flow_reason_splits_river_and_tide(self):
        f = flow([speed(1.3, river=0.9)])
        self.assertIn("river 0.9 + tide +0.4", f["reasons"][0])

    def test_very_low_tide_is_amber(self):
        f = rules.eval_tide([at_level(0.1), at_level(-0.27)], TH)
        self.assertEqual((f["level"], f["value"]), ("amber", "Very low"))
        self.assertIn("Very low tide: down to -0.27 m", f["reasons"][0])
        self.assertEqual(rules.eval_tide([at_level(-0.26)], TH)["level"], "green")
        self.assertEqual(rules.eval_tide([at_level(-0.9)], TH)["level"], "amber")  # never red
        self.assertEqual(rules.eval_tide([], TH)["level"], "unknown")

    def test_low_tide_is_separate_from_flow(self):
        self.assertEqual(flow([at_level(-0.3)])["level"], "green")

    def test_no_flow_estimate_is_unknown(self):
        self.assertEqual(flow([])["level"], "unknown")

    def test_upstream_gauge_rising_fast_is_yellow_at_most(self):
        rising = [{"role": "upstream", "name": "Darraweit Guim", "level_m": 1.5, "rise_m_per_hr": 0.6}]
        self.assertEqual(flow(gauges=rising)["level"], "amber")

    def test_upstream_rise_ignored_for_sessions_too_far_away(self):
        rising = [{"role": "upstream", "name": "Darraweit Guim", "level_m": 1.5, "rise_m_per_hr": 0.6}]
        self.assertEqual(flow(gauges=rising, upstream_applies=False)["level"], "green")

    def test_flood_watch_only_counts_when_it_applies(self):
        w = rules.classify_warnings([{"title": "Flood Watch for parts of Central Victoria", "link": ""}], TH)
        self.assertEqual(flow(warnings=w)["level"], "amber")
        self.assertEqual(flow(warnings=w, watch_applies=False)["level"], "green")

    def test_flood_watch_must_list_the_maribyrnong(self):
        # 27 Nov 2026: a Central flood watch for the Yarra, Goulburn etc. but not the Maribyrnong.
        title = "26/13:09 EDT Initial Flood Watch for parts of North West, Central and North East catchments"
        elsewhere = "Catchments likely to be affected include: Yarra River downstream of Warrandyte Loddon River"
        here = "Catchments likely to be affected include: Werribee River Maribyrnong River"
        self.assertEqual(rules.classify_warnings([{"title": title, "link": "", "text": elsewhere}], TH)["flood_watch"], [])
        self.assertEqual(len(rules.classify_warnings([{"title": title, "link": "", "text": here}], TH)["flood_watch"]), 1)
        # Page couldn't be read: the title decides.
        self.assertEqual(len(rules.classify_warnings([{"title": title, "link": "", "text": None}], TH)["flood_watch"]), 1)

    def test_maribyrnong_flood_warning_is_red(self):
        w = rules.classify_warnings([{"title": "03/10:00 EST Minor Flood Warning for the Maribyrnong River", "link": ""}], TH)
        self.assertEqual(flow(warnings=w)["level"], "red")
        self.assertEqual(flow([], warnings=w)["level"], "red")

    def test_cancelled_and_other_river_warnings_ignored(self):
        w = rules.classify_warnings([
            {"title": "Cancellation of Flood Warning for the Maribyrnong River", "link": ""},
            {"title": "Moderate Flood Warning for the Werribee River", "link": ""},
            {"title": "Final Flood Watch for parts of Gippsland, North East, Central, South West and North West Victoria", "link": ""},
            {"title": "03/10:00 EST Final Flood Warning for the Maribyrnong River", "link": ""},
        ], TH)
        self.assertEqual(w["flood_watch"] + w["flood"], [])
        self.assertEqual(flow(warnings=w)["level"], "green")

    def test_missing_forecast_is_unknown_not_green(self):
        r = session([None] * 3, morning="day")
        self.assertEqual(r["factors"]["wind"]["level"], "unknown")
        self.assertNotEqual(r["overall"], "green")


    def test_evening_after_sunset_needs_lights(self):
        # Mon 5 Oct: sunset ~19:28, session ends 20:00.
        start = datetime(2026, 10, 5, 18, 0, tzinfo=TZ)
        end = datetime(2026, 10, 5, 20, 0, tzinfo=TZ)
        f = rules.eval_darkness(start, end, LAT, LON, TH, is_morning=False)
        self.assertTrue(f["active"])
        self.assertRegex(f["lights"]["short"], r"^Lights from 7:2\dpm$")
        self.assertIn("sunset 7:2", f["lights"]["detail"])

    def test_weekend_morning_after_sunrise_needs_no_lights(self):
        # Sat 9 Jan 2027: sunrise ~06:05, weekend session 06:30-08:00.
        start = datetime(2027, 1, 9, 6, 30, tzinfo=TZ)
        f = rules.eval_darkness(start, start.replace(hour=8), LAT, LON, TH, is_morning=True)
        self.assertFalse(f["active"])

    def test_drivers_name_the_flow(self):
        r = session([hour()] * 3, morning="day", flow_rows=FAST_FLOW)
        self.assertEqual(r["drivers"], ["Flow"])


    def test_thunderstorm_in_session_is_amber_likely(self):
        r = session([hour(), hour(code=95), hour()], morning="day")
        self.assertEqual(r["factors"]["lightning"]["level"], "amber")
        self.assertEqual(r["factors"]["lightning"]["value"], "Likely")
        self.assertEqual(r["overall"], "amber")
        self.assertIn("Lightning", r["drivers"])

    def test_thunder_in_day_text_is_green_possible(self):
        # "Possible" is only a note: the light stays green until a storm is "Likely".
        r = session([hour()] * 3, morning="day", day_text="Possible thunderstorm.")
        self.assertEqual(r["factors"]["lightning"]["level"], "green")
        self.assertEqual(r["factors"]["lightning"]["value"], "Possible")
        self.assertEqual(r["overall"], "green")

    def test_unstable_air_with_rain_is_green_possible(self):
        f = rules.eval_lightning([hour(cape=1500, rain=0.5)], "", NO_WARNINGS, TH, False,
                                 datetime(2026, 10, 10, 10, 0, tzinfo=TZ), datetime(2026, 10, 10, 11, 30, tzinfo=TZ))
        self.assertEqual((f["level"], f["value"]), ("green", "Possible"))

    def test_afternoon_thunder_spares_the_morning(self):
        text = "Mostly sunny morning. The chance of a thunderstorm in the afternoon."
        r = session([hour()] * 3, morning=True, day_text=text)
        self.assertEqual(r["factors"]["lightning"]["value"], "None")
        self.assertIn("not during this session", r["factors"]["lightning"]["reasons"][0])
        self.assertEqual(r["overall"], "green")

    def test_afternoon_thunder_still_flags_the_evening(self):
        text = "Mostly sunny morning. The chance of a thunderstorm in the afternoon."
        r = session([hour()] * 3, morning=False, day_text=text)
        self.assertEqual(r["factors"]["lightning"]["value"], "Possible")

    def test_morning_thunder_spares_the_evening(self):
        r = session([hour()] * 3, morning=False, day_text="Possible thunderstorm in the morning.")
        self.assertEqual(r["factors"]["lightning"]["value"], "None")

    def test_overnight_thunder_flags_the_early_morning(self):
        r = session([hour()] * 3, morning=True, day_text="Possible thunderstorm overnight then clearing.")
        self.assertEqual(r["factors"]["lightning"]["value"], "Possible")

    def test_thunder_in_session_is_amber_whatever_the_text_says(self):
        r = session([hour(code=95)] * 3, morning=True, day_text="Possible thunderstorm in the afternoon.")
        self.assertEqual(r["factors"]["lightning"]["level"], "amber")

    def test_damaging_winds_text_does_not_affect_lightning(self):
        r = session([hour()] * 3, morning="day", day_text="Damaging winds possible.")
        self.assertEqual(r["factors"]["lightning"]["level"], "green")

    def test_warnings_split_between_lightning_and_wind(self):
        w = rules.classify_warnings([
            {"title": "Severe Thunderstorm Warning for Central Forecast District", "link": ""},
            {"title": "Severe Weather Warning for Central Forecast District", "link": ""},
        ], TH)
        self.assertEqual(len(w["thunderstorm"]), 1)
        self.assertEqual(len(w["severe_weather"]), 1)
        r = session([hour()] * 3, morning="day", warnings=w)
        self.assertEqual(r["factors"]["lightning"]["level"], "amber")
        self.assertEqual(r["factors"]["lightning"]["value"], "Likely")
        self.assertEqual(r["factors"]["wind"]["level"], "amber")  # a warning, not a no-go
        self.assertIn("BOM warning", r["factors"]["wind"]["reasons"][0])

    def test_severe_weather_warning_leaves_strong_wind_red(self):
        w = rules.classify_warnings([{"title": "Severe Weather Warning for Central Forecast District", "link": ""}], TH)
        self.assertEqual(rules.eval_wind([hour(wind=65)], TH, w, True)["level"], "red")

    def test_severe_weather_warning_must_name_melbourne(self):
        # 27 Nov 2026: heavy rain in the ranges, towns listed don't include Melbourne.
        title = ("27/04:22 EDT Severe Weather Warning for North Central, North East and parts of Central, "
                 "East Gippsland, Northern Country and West and South Gippsland Forecast Districts.")
        away = "Locations which may be affected include Shepparton, Seymour, Wangaratta, Daylesford, Bright and Falls Creek."
        near = "Locations which may be affected include Melbourne, Geelong and Sunbury."
        self.assertEqual(rules.classify_warnings([{"title": title, "link": "", "text": away}], TH)["severe_weather"], [])
        self.assertEqual(len(rules.classify_warnings([{"title": title, "link": "", "text": near}], TH)["severe_weather"]), 1)

    def test_north_central_alone_is_not_central(self):
        w = rules.classify_warnings([
            {"title": "Severe Thunderstorm Warning for North Central Forecast District", "link": ""},
            {"title": "Flood Watch for North Central catchments", "link": ""},
        ], TH)
        self.assertEqual(w["thunderstorm"] + w["flood_watch"], [])

    def test_warning_text_skips_the_site_menus(self):
        page = ('<ul><li>Melbourne Forecast</li></ul><div id="content"><p>IDV21037</p>'
                '<p>Locations which may be affected include Shepparton &amp; Bright.</p></div>'
                '<div id="footer">Melbourne</div>')
        text = sources.warning_text(page, "http://reg.bom.gov.au/products/IDV21037.shtml")
        self.assertEqual(text, "IDV21037 Locations which may be affected include Shepparton & Bright.")


class Combinations(unittest.TestCase):
    def test_dark_plus_thick_fog_stays_amber(self):
        # Friday 30 Oct 2026: forecast 80-120 m and fog codes all morning, but no fog on the river.
        r = session([hour(visibility=v, code=45) for v in (120, 80, 100)], morning=True)
        self.assertEqual(r["factors"]["visibility"]["level"], "amber")
        self.assertEqual(r["combinations"], [])
        self.assertEqual(r["overall"], "amber", r)

    def test_fog_counts_toward_three_yellows(self):
        r = session([hour(visibility=800, rain=0.5)] * 3, morning=True, flow_rows=FAST_FLOW)
        self.assertEqual(r["overall"], "red", r)
        self.assertIn("Fog", r["drivers"])

    def test_dark_plus_rain_is_no_longer_red(self):
        r = session([hour(rain=0.5)] * 3, morning=True)
        self.assertEqual(r["combinations"], [])
        self.assertEqual(r["overall"], "amber", r)

    def test_three_yellows_make_overall_red(self):
        yellow = dict(temp=8, rain=2.5)
        r = session([hour(**yellow)] * 3, morning="day", flow_rows=FAST_FLOW)
        levels = {k: f["level"] for k, f in r["factors"].items()}
        self.assertEqual(r["overall"], "red", levels)
        self.assertEqual(r["drivers"][0], "3 yellows")

    def test_low_tide_does_not_count_toward_three_yellows(self):
        r = session([hour(temp=8, rain=2.5)] * 3, morning="day", flow_rows=[at_level(-0.3)])
        self.assertEqual(r["factors"]["tide"]["level"], "amber")
        self.assertEqual(r["overall"], "amber", r)

    def test_hot_does_not_count_toward_three_yellows(self):
        r = session([hour(temp=35, rain=2.5)] * 3, morning="day", flow_rows=FAST_FLOW)
        self.assertEqual(r["factors"]["temp"]["level"], "amber")
        self.assertEqual(r["overall"], "amber", r)

    def test_two_yellows_stay_yellow(self):
        r = session([hour(rain=2.5)] * 3, morning="day", flow_rows=FAST_FLOW)
        self.assertEqual(r["overall"], "amber", r)

    def test_rain_plus_wind_is_no_longer_red(self):
        r = session([hour(rain=0.5, wind=35)] * 3, morning="day")
        self.assertEqual(r["combinations"], [])
        self.assertEqual(r["factors"]["wind"]["level"], "amber")
        self.assertEqual(r["overall"], "amber", r)

    def test_rain_is_yellow(self):
        r = session([hour(rain=0.5)] * 3, morning="day")
        self.assertEqual(r["factors"]["rain"]["level"], "amber")
        self.assertEqual(r["overall"], "amber", r)

    def test_drizzle_is_green(self):
        r = session([hour(rain=0.3)] * 3, morning="day")
        self.assertEqual(r["factors"]["rain"]["value"], "Drizzle")
        self.assertEqual(r["overall"], "green", r)

    def test_fast_flow_is_not_part_of_a_combination(self):
        r = session([hour()] * 3, morning="day", flow_rows=FAST_FLOW)
        self.assertEqual(r["overall"], "amber")
        self.assertEqual(r["combinations"], [])


class Sun(unittest.TestCase):
    def test_sunrise_melbourne_after_dst(self):
        day = datetime(2026, 10, 10, tzinfo=TZ)
        sr = rules.sun_crossing(day, LAT, LON, -0.833, rising=True)
        self.assertEqual((sr.hour, sr.minute // 10), (6, 4))  # ~06:4x AEDT


if __name__ == "__main__":
    unittest.main()
