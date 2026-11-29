"""Risk rules: turn raw data into a traffic light per factor per session.

Every function here is pure (no network), so it can be unit tested.
Levels: "green", "amber", "red", or "unknown" (data missing - check manually).
"""
import copy
import math
import re
from datetime import datetime, timedelta, timezone

GREEN, AMBER, RED, UNKNOWN = "green", "amber", "red", "unknown"
_RANK = {GREEN: 0, UNKNOWN: 1, AMBER: 2, RED: 3}

# Row order on the dashboard.
FACTORS = [
    ("wind", "Wind"),
    ("temp", "Temperature"),
    ("rain", "Rain"),
    ("lightning", "Lightning"),
    ("visibility", "Fog"),
    ("flow", "Flow"),
    ("tide", "Tide"),
]

THUNDER_CODES = {95, 96, 99}
FOG_CODES = {45, 48}


def clock(t):
    """12-hour time as shown on the page: 6:50am, 7pm."""
    h12 = t.hour % 12 or 12
    return f"{h12}{f':{t.minute:02d}' if t.minute else ''}{'am' if t.hour < 12 else 'pm'}"


def clock_range(a, b):
    """5:30–7am, 6–8pm, 11:30am–1pm."""
    ca, cb = clock(a), clock(b)
    return f"{ca[:-2]}–{cb}" if ca[-2:] == cb[-2:] else f"{ca}–{cb}"


def worst(*levels):
    return max(levels, key=lambda lv: _RANK[lv]) if levels else UNKNOWN


def factor(level, value, *reasons):
    return {"level": level, "value": value, "reasons": [r for r in reasons if r]}


def _band(x, amber, red=None):
    if red is not None and x >= red:
        return RED
    if x >= amber:
        return AMBER
    return GREEN


# ---------------------------------------------------------------- weather

def eval_wind(hours, th, warnings=None, within_warning_window=False):
    vals = [h["wind"] for h in hours if h and h.get("wind") is not None]
    if not vals:
        return factor(UNKNOWN, "?", "No wind forecast available")
    w = round(max(vals))  # judge on the same whole km/h we display
    windiest = max((h for h in hours if h and h.get("wind") is not None), key=lambda h: h["wind"])
    lv = _band(w, th["wind_kmh"]["amber"], th["wind_kmh"]["red"])
    gusts = [h["gust"] for h in hours if h and h.get("gust") is not None]
    gust_txt = f"Gusts to {max(gusts):.0f} km/h" if gusts else ""
    reasons = [f"Wind up to {w:.0f} km/h (yellow from {th['wind_kmh']['amber']}, red from {th['wind_kmh']['red']})",
               gust_txt]
    if warnings and within_warning_window:
        for warn in warnings["severe_weather"]:
            lv = worst(lv, AMBER)  # a warning, not a no-go: yellow unless the wind itself is red
            reasons.insert(0, f"BOM warning: {warning_title(warn)}")
    f = factor(lv, f"{w:.0f} km/h", *reasons)
    f["wind_from_deg"] = windiest.get("wind_dir")  # where the windiest hour's wind comes from; drawn as an arrow
    return f


def eval_temp(hours, th):
    vals = [h["temp"] for h in hours if h and h.get("temp") is not None]
    if not vals:
        return factor(UNKNOWN, "?", "No temperature forecast available")
    hi, lo = round(max(vals)), round(min(vals))  # judge on the same whole degrees we display
    lv = _band(hi, th["heat_c"]["amber"], th["heat_c"]["red"])
    reasons = []
    if lv != GREEN:
        reasons.append(f"Hot: up to {hi}°C (yellow from {th['heat_c']['amber']}, red from {th['heat_c']['red']})")
    if lo < th["cold_c"]["amber"]:
        lv = worst(lv, AMBER)
        reasons.append(f"Cold: down to {lo}°C (yellow under {th['cold_c']['amber']}) – dress for a swim")
    if not reasons:
        reasons.append(f"{lo}°C" if lo == hi else f"{lo}–{hi}°C")
    value = f"{hi:.0f}°C" if hi >= th["heat_c"]["amber"] else f"{lo:.0f}°C"
    f = factor(lv, value, *reasons)
    f["cold"] = lo < th["cold_c"]["amber"]  # only a cold yellow counts toward the 3-yellows rule
    return f


def eval_rain(hours, th):
    vals = [h["rain"] for h in hours if h and h.get("rain") is not None]
    if not vals:
        return factor(UNKNOWN, "?", "No rain forecast available")
    rt = th["rain_mm_per_hr"]
    r = round(max(vals), 1)  # judge on the same rounded number the details show
    lv = _band(r, rt["amber"], rt.get("red"))
    if r < rt["drizzle"]:
        return factor(GREEN, "Dry", "No rain forecast")
    if r < rt["amber"]:
        return factor(lv, "Drizzle", f"Drizzle, up to {r:.1f} mm/hr – fine to row through (yellow from {rt['amber']})")
    if r < rt["heavy"]:
        return factor(lv, "Rain", f"Rain, up to {r:.1f} mm/hr – take a raincoat (yellow from {rt['amber']})")
    return factor(lv, "Heavy", f"Heavy rain, up to {r:.1f} mm/hr (heavy from {rt['heavy']})")


def text_mentions(day_text, lt, start, end):
    """Storm words in BOM's day text, split into (during this session, at another time of day).

    Each sentence is read on its own: "Thunderstorm in the afternoon." only counts for sessions
    overlapping the afternoon hours; a sentence naming no time of day counts for every session.
    Returns two phrases like "thunder in the afternoon", or "" when there's nothing.
    """
    s0 = start.hour + start.minute / 60
    s1 = s0 + (end - start).total_seconds() / 3600
    during, other = [], []
    for sentence in re.split(r"[.;]", (day_text or "").lower()):
        words = [k for k in lt["text_keywords_amber"] if k in sentence]
        if not words:
            continue
        periods = [p for p in lt["text_periods"] if p in sentence]
        phrase = ", ".join(words) + (f" in the {' and '.join(periods)}" if periods else "")
        overlaps = not periods or any(a < s1 and s0 < b for p in periods for a, b in lt["text_periods"][p])
        (during if overlaps else other).append(phrase)
    return "; ".join(during), "; ".join(other)


def eval_lightning(hours, day_text, warnings, th, within_warning_window, start, end):
    """Storms are too hard to forecast to call a no-go, so this is yellow at most.
    Yellow 'Likely': a thunderstorm forecast in the session or a BOM warning.
    Green 'Possible': BOM's text mentions storms during the session, or unstable air with rain."""
    lt = th["lightning"]
    lv, reasons, likely, possible = GREEN, [], False, False
    known = [h for h in hours if h]
    if any(h.get("code") in THUNDER_CODES for h in known):
        lv, likely = AMBER, True
        reasons.append("Thunderstorm forecast during the session")
    if within_warning_window:
        for w in warnings["thunderstorm"]:
            lv, likely = AMBER, True
            reasons.append(f"BOM warning: {warning_title(w)}")
    cape_hit = [h for h in known if (h.get("cape") or 0) >= lt["cape_amber"] and (h.get("rain") or 0) >= lt["cape_rain_mm"]]
    if cape_hit:
        possible = True
        reasons.append("Unstable air with rain – storms could develop")
    hits, elsewhere = text_mentions(day_text, lt, start, end)
    if hits:
        possible = True
        reasons.append(f"BOM forecast mentions {hits}")
    elif elsewhere:
        reasons.append(f"BOM forecast mentions {elsewhere} – not during this session")
    if not known and day_text is None:
        return factor(UNKNOWN, "?", "No forecast available")
    if not reasons:
        reasons.append("No thunderstorms forecast")
    reasons.append("See lightning or hear thunder? Off the water; wait 30 min after the last thunder.")
    return factor(lv, "Likely" if likely else "Possible" if possible else "None", *reasons)


def _vis_text(m):
    """Visibility as shown on the page: metres (to 10 m) under 2 km, otherwise km."""
    return f"{m:,.0f} m" if m < 2000 else f"{m / 1000:.1f} km"


def eval_visibility(hours, day_text, is_morning, th):
    vt = th["visibility_m"]
    vals = [h["visibility"] for h in hours if h and h.get("visibility") is not None]
    fog_code = any(h and h.get("code") in FOG_CODES for h in hours)
    bom_fog = is_morning and any(k in (day_text or "").lower() for k in th["fog_keywords"])
    reasons = []
    v = None
    if vals:
        v = round(min(vals), -1)  # judge on the same rounded value we display
        lv = GREEN if v >= vt["amber"] else AMBER  # never red: the forecast is often wrong about fog
        if lv == AMBER:
            reasons.append(f"Visibility down to {_vis_text(v)} (yellow under {vt['amber']:,} m)")
        else:
            reasons.append(f"Visibility {_vis_text(v)}" if v < 10000 else "Visibility 10 km+")
    elif fog_code or bom_fog:
        lv = AMBER  # no visibility number, so go on the fog forecast
    else:
        return factor(UNKNOWN, "?", "No forecast available")
    # A fog code or BOM's "fog" only sets the light when there's no visibility number.
    if fog_code:
        reasons.append("Fog forecast")
    if bom_fog:
        reasons.append("BOM forecast mentions fog")
    if lv == AMBER:
        reasons.append("Forecast fog is often wrong – check at the river")
    value = (_vis_text(v) if v < 10000 else "Good") if v is not None else "Fog"
    return factor(lv, value, *reasons)


# ---------------------------------------------------------------- darkness

def sun_elevation(when: datetime, lat, lon):
    """Approximate solar elevation in degrees (accurate to ~0.1°)."""
    n = when.astimezone(timezone.utc).timestamp() / 86400 + 2440587.5 - 2451545.0
    L = (280.460 + 0.9856474 * n) % 360
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = math.radians(L + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.0000004 * n)
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    dec = math.asin(math.sin(eps) * math.sin(lam))
    gmst = (18.697374558 + 24.06570982441908 * n) % 24
    ha = math.radians(gmst * 15 + lon) - ra
    la = math.radians(lat)
    return math.degrees(math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha)))


def sun_crossing(day_start: datetime, lat, lon, angle, rising):
    """Local time the sun crosses `angle` degrees (rising=morning, else evening), to the minute."""
    noon = day_start.replace(hour=13, minute=0)
    lo, hi = (day_start, noon) if rising else (noon, day_start + timedelta(hours=23, minutes=59))
    f = lambda t: sun_elevation(t, lat, lon) - angle
    if (f(lo) > 0) == (f(hi) > 0):
        return None
    for _ in range(25):
        mid = lo + (hi - lo) / 2
        if (f(mid) > 0) == (f(lo) > 0):
            lo = mid
        else:
            hi = mid
    return lo.replace(second=0, microsecond=0)


def eval_darkness(start, end, lat, lon, th, is_morning):
    """When boat lights are needed: any part of the session before sunrise or after sunset.
    Not a traffic light on its own - it only matters in combinations that list it.
    Returns a factor flagged `active` when dark, plus a `lights` note for the page."""
    day0 = start.replace(hour=0, minute=0, second=0, microsecond=0)
    angle = th["darkness"]["dark_below_deg"]
    sunrise = sun_crossing(day0, lat, lon, angle, rising=True)
    sunset = sun_crossing(day0, lat, lon, angle, rising=False)
    if sunrise is None or sunset is None:
        f = factor(UNKNOWN, "?", "Could not work out sunrise/sunset")
        f["lights"] = None
        return f
    short, detail = [], []
    if start < sunrise:
        short.append(f"Lights to {clock(min(sunrise, end))}")
        detail.append(f"Lights needed {clock_range(start, min(sunrise, end))} (sunrise {clock(sunrise)})")
    if end > sunset:
        short.append(f"Lights from {clock(max(sunset, start))}")
        detail.append(f"Lights needed {clock_range(max(sunset, start), end)} (sunset {clock(sunset)})")
    f = factor(GREEN, "Dark" if short else "Light", *detail)
    f["active"] = bool(short)
    f["lights"] = {"needed": bool(short), "short": " · ".join(short), "detail": "; ".join(detail)} if short else \
        {"needed": False, "short": "", "detail": f"No lights needed (sunrise {clock(sunrise)}, sunset {clock(sunset)})"}
    return f


# ---------------------------------------------------------------- tide

def tide_at(extremes, when: datetime):
    """(height_m, rate_m_per_hr) by cosine interpolation between high/low predictions."""
    pts = sorted((datetime.fromisoformat(e["time"]), e["height"]) for e in extremes)
    for (t0, h0), (t1, h1) in zip(pts, pts[1:]):
        if t0 <= when <= t1:
            span = (t1 - t0).total_seconds() / 3600
            f = (when - t0).total_seconds() / 3600 / span
            height = h0 + (h1 - h0) * (1 - math.cos(math.pi * f)) / 2
            rate = (h1 - h0) * math.pi / (2 * span) * math.sin(math.pi * f)
            return height, rate
    return None, None


# ---------------------------------------------------------------- river flow

def warning_title(w):
    """BOM titles start with an issue stamp like '03/12:58 EST' - drop it."""
    return re.sub(r"^\d{2}/\d{2}:\d{2} \w+ ", "", w["title"])


_CENTRAL = re.compile(r"(?<!north )\bcentral\b")  # the Central district/catchments, not North Central


def _names(text, words):
    return any(re.search(rf"\b{re.escape(w)}\b", text) for w in words)


def classify_warnings(warnings, th):
    """Split BOM warnings into those relevant to the Maribyrnong and Melbourne.

    The title says only the region ("parts of Central"), so a warning whose title passes is then
    checked against its own wording (w["text"]): a Flood Watch must name the Maribyrnong, a storm or
    severe weather warning must name Melbourne or a nearby suburb (th["warning_places"]). If the
    wording couldn't be read (text None), the title alone decides, so a real warning is never missed."""
    places = th["warning_places"]
    out = {"flood": [], "flood_watch": [], "thunderstorm": [], "severe_weather": []}
    for w in warnings or []:
        tl = w["title"].lower()
        text = w.get("text")
        text = text.lower() if text else None
        if "cancellation" in tl or tl.startswith("final ") or " final " in tl:
            continue  # "Final ..." means the warning or watch has ended
        here = "maribyrnong" in tl or "melbourne" in tl or bool(_CENTRAL.search(tl))
        if "maribyrnong" in tl and "flood warning" in tl:
            out["flood"].append(w)
        elif "flood watch" in tl and here and (text is None or _names(text, places["flood_watch"])):
            out["flood_watch"].append(w)
        elif "severe thunderstorm" in tl and here and (text is None or _names(text, places["weather"])):
            out["thunderstorm"].append(w)
        elif "severe weather" in tl and here and (text is None or _names(text, places["weather"])):
            out["severe_weather"].append(w)
    return out


def _kmh(v):
    return f"{abs(v):.1f} km/h {'out' if v >= 0 else 'in'}"


def eval_flow(rows, gauges, warnings, th, watch_applies=True, note="", upstream_applies=True):
    """Water speed at the course during a session (flow_model rows: speed_kmh = river + tide, positive = out).
    Also red for a BOM Maribyrnong Flood Warning, yellow for a Flood Watch if `watch_applies` (sessions in
    the next 24 hours), and yellow for an upstream gauge rising fast (a pulse the forecast can't see) if
    `upstream_applies` (sessions starting soon: today's reading says nothing about a session days away)."""
    ft = th["flow"]
    band = ft["speed_kmh"]
    lv, reasons, value, direction = GREEN, [], "?", None
    if rows:
        fast = max(rows, key=lambda r: abs(r["speed_kmh"]))
        speed = round(abs(fast["speed_kmh"]), 1)  # judge on the same rounded number we display
        lv = _band(speed, band["amber"], band["red"])
        value = f"{speed:.1f} km/h"
        direction = "out" if fast["speed_kmh"] >= 0 else "in"
        reasons.append(f"Up to {_kmh(fast['speed_kmh'])} (river {fast['river_kmh']:.1f} + tide {fast['tide_kmh']:+.1f}; "
                       f"yellow from {band['amber']}, red from {band['red']})")
        reasons.append(f"Keilor flow {fast['flow_m3s']:.0f} m³/s{f'. {note}' if note else ''}")
    for g in gauges:
        rise = g.get("rise_m_per_hr")
        if rise is None or g["role"] == "course" or not upstream_applies:
            continue
        rise = round(rise, 2)  # judge on the same rounded number we display
        rlv = _band(rise, ft["upstream_rise_m_per_hr"]["amber"], ft["upstream_rise_m_per_hr"]["red"])
        if rlv == RED:
            rlv = AMBER  # a rising upstream gauge is an early warning only: yellow at most
        if rlv != GREEN:
            reasons.append(f"Upstream: {g['name']} rising {rise:.2f} m/hr")
        lv = worst(lv, rlv)
    for w in warnings["flood"]:
        lv = RED
        reasons.append(f"BOM warning: {warning_title(w)}")
    for w in (warnings["flood_watch"] if watch_applies else []):
        lv = worst(lv, AMBER)
        reasons.append(f"BOM: {warning_title(w)}")
    if not rows and not warnings["flood"]:
        lv = worst(lv, UNKNOWN)
        reasons.append("No water speed estimate (Keilor flow or tide missing) – check the river yourself")
    f = factor(lv, value, *reasons)
    f["direction"] = direction  # "out" (downstream), "in" (upstream) or None; drawn as an arrow
    return f


def eval_tide(rows, th):
    """Very low water at Poyntons during a session (flow_model rows, poyntons_m on the gauge datum).
    Launching and landing are harder. Yellow at most, and not part of the 3-yellows rule."""
    levels = [r["poyntons_m"] for r in rows if r.get("poyntons_m") is not None]
    if not levels:
        return factor(UNKNOWN, "?", "No tide forecast available")
    low = round(min(levels), 2)  # judge on the same rounded number we display
    limit = th["tide_level_m"]["amber"]
    if low < limit:
        return factor(AMBER, "Very low", f"Very low tide: down to {low:.2f} m at Poyntons (yellow under "
                      f"{limit:.2f} m, the lowest 5% of the year) – launching and landing are harder")
    return factor(GREEN, "OK", f"Lowest water {low:.2f} m at Poyntons (yellow under {limit:.2f} m)")


# ---------------------------------------------------------------- session

def is_active(f):
    """A factor 'counts' towards a combination if it is amber/red, or flagged active (e.g. dark)."""
    return f.get("active") or f["level"] in (AMBER, RED)


def apply_combinations(factors, combos):
    """Raise factors to red when dangerous conditions occur together.

    Each combo lists groups like ["darkness", "rain"] or ["rain", "wind|lightning"];
    '|' means any of those factors satisfies that slot. "requires": {"<factor>": "<flag>"} means that
    factor only counts when it also carries that flag.
    """
    hits = []
    for combo in combos:
        need = combo.get("requires", {})
        counts = lambda k: k in factors and is_active(factors[k]) and (k not in need or factors[k].get(need[k]))
        matched = []
        for slot in combo["factors"]:
            found = [k for k in slot.split("|") if counts(k)]
            if not found:
                break
            matched += found
        else:
            hits.append(combo["label"])
            for k in matched:
                factors[k]["level"] = combo.get("level", RED)
                factors[k]["reasons"].insert(0, f"{combo['label']}: {combo['why']}")
                factors[k]["combo"] = combo["label"]
    return hits


def evaluate_session(*, start, end, is_morning, hours, day_text, warnings, flow, tide, lat, lon, th, now):
    within_warning_window = start - now < timedelta(hours=24)
    factors = {
        "wind": eval_wind(hours, th, warnings, within_warning_window),
        "temp": eval_temp(hours, th),
        "rain": eval_rain(hours, th),
        "lightning": eval_lightning(hours, day_text, warnings, th, within_warning_window, start, end),
        "visibility": eval_visibility(hours, day_text, is_morning, th),
        "flow": copy.deepcopy(flow),
        "tide": tide,
    }
    # Darkness isn't a light of its own, but can take part in combinations.
    dark = eval_darkness(start, end, lat, lon, th, is_morning)
    combos = apply_combinations({**factors, "darkness": dark}, th["combinations"])
    overall = worst(*(f["level"] for f in factors.values()))
    many = many_yellows(factors, th["yellow_count_red"])
    if many:
        overall = RED
    return {"overall": overall, "factors": factors, "combinations": combos,
            "drivers": [f"{len(many)} yellows"] + many if many else drivers(factors, overall),
            "lights": dark["lights"]}


def many_yellows(factors, rule):
    """Names of the yellow lights if enough of the listed factors are yellow at once, else [].
    "requires": {"<factor>": "<flag>"} means that factor only counts when it also carries that flag."""
    labels = dict(FACTORS)
    need = rule.get("requires", {})
    yellow = [labels[k] for k in rule["factors"]
              if factors[k]["level"] == AMBER and (k not in need or factors[k].get(need[k]))]
    return yellow if len(yellow) >= rule["min"] else []


def drivers(factors, overall):
    """Short labels for what set the overall light, e.g. ["Wind"] or ["3 yellows", "Rain", "Fog", "Flow"]."""
    if overall == GREEN:
        return []
    labels = dict(FACTORS)
    out = []
    for k, f in factors.items():
        if f["level"] != overall:
            continue
        name = f.get("combo") or labels[k]
        if name not in out:
            out.append(name)
    return out
