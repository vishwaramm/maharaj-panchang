"""Compute local civil-day Panchang intervals using Swiss Ephemeris."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from math import floor
from zoneinfo import ZoneInfo

import swisseph as swe

from calendar_db import reference_value

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
EPOCH_JD = 2440587.5
SIX_HOURS = .25
RULESET = "maharaj-hindustani-v3"


def julian(value):
    return EPOCH_JD + (value - EPOCH).total_seconds() / 86400


def instant(jd):
    return EPOCH + timedelta(seconds=round((jd - EPOCH_JD) * 86400))


def iso(jd):
    return instant(jd).isoformat().replace("+00:00", "Z")


@lru_cache(maxsize=16384)
def positions(jd):
    sun = swe.calc_ut(jd, swe.SUN, swe.FLG_SWIEPH)[0][0]
    moon = swe.calc_ut(jd, swe.MOON, swe.FLG_SWIEPH)[0][0]
    swe.set_sid_mode(swe.SIDM_LAHIRI)
    ayanamsa = swe.get_ayanamsa_ut(jd)
    return sun, moon, ayanamsa


@lru_cache(maxsize=4096)
def sidereal_solar_longitude(jd):
    swe.set_sid_mode(swe.SIDM_LAHIRI)
    return swe.calc_ut(jd, swe.SUN, swe.FLG_SWIEPH | swe.FLG_SIDEREAL)[0][0]


def angular_index(jd, field):
    if field == "solar_sign":
        return floor(sidereal_solar_longitude(jd) % 360 / 30) + 1
    sun, moon, lahiri = positions(jd)
    angle, divisions = {
        "tithi": (moon - sun, 30),
        "karana": (moon - sun, 60),
        "nakshatra": (moon - lahiri, 27),
        "yoga": (moon + sun - 2 * lahiri, 27),
    }[field]
    return floor((angle % 360) * divisions / 360) + 1


def transition(field, left, right, original):
    while right - left > .25 / 86400:
        middle = (left + right) / 2
        if angular_index(middle, field) == original:
            left = middle
        else:
            right = middle
    return right


def intervals(field, start, stop):
    # A six-hour step is shorter than a single karana. Search angular wraps by index.
    cursor = start
    index = angular_index(cursor, field)
    begins = cursor
    while cursor < stop:
        following = min(cursor + SIX_HOURS, stop)
        index_then = angular_index(following, field)
        if index_then != index:
            edge = transition(field, cursor, following, index)
            yield index, begins, edge
            begins = edge
            index = index_then
        cursor = following
    yield index, begins, stop


@lru_cache(maxsize=4096)
def solar_day(day, latitude, longitude, zone):
    midnight = julian(datetime.combine(day, time.min, zone))
    times = []
    for flag in (swe.CALC_RISE, swe.CALC_SET):
        status, events = swe.rise_trans(midnight, swe.SUN, swe.BIT_DISC_CENTER | flag, (longitude, latitude, 0))
        if status != 0 or instant(events[0]).astimezone(zone).date() != day:
            raise ValueError("No local sunrise or sunset for this date")
        times.append(events[0])
    if times[0] >= times[1]:
        raise ValueError("Local daylight interval is unavailable")
    return times


def lunar_months(tithis):
    new_moons = [end for index, _, end in tithis[:-1] if index == 30]
    for start, end in zip(new_moons, new_moons[1:]):
        sun, _, ayanamsa = positions(start)
        next_sun, _, next_ayanamsa = positions(end)
        sign = floor((sun - ayanamsa) % 360 / 30)
        next_sign = floor((next_sun - next_ayanamsa) % 360 / 30)
        yield start, end, (sign + 1) % 12 + 1, sign == next_sign


def karana_index(segment):
    if segment == 1:
        return 1
    if segment >= 58:
        return segment - 49
    return (segment - 2) % 7 + 2


def normalized_calendar(context, solar, tithis, months):
    zone = ZoneInfo(context.timezone)
    midnight = julian(datetime.combine(context.date, time.min, zone))
    tomorrow = julian(datetime.combine(context.date + timedelta(days=1), time.min, zone))
    sunrise, sunset = solar(context.date)
    tithi = next(index for index, start, end in tithis if start <= sunrise < end)
    _, _, month, adhika = next(record for record in months if record[0] <= sunrise < record[1])
    if context.convention == "purnimanta" and tithi > 15:
        month = month % 12 + 1
    label = reference_value("guidance.maasa_names")[month - 1]
    values = {
        "sunrise": iso(sunrise), "sunset": iso(sunset), "month": ("Adhika " if adhika else "") + label,
        "paksha": "Shukla" if tithi <= 15 else "Krishna",
    }
    for field in ("tithi", "nakshatra", "yoga", "karana"):
        catalog = reference_value(f"guidance.{field}_names")
        series = tithis if field == "tithi" else intervals(field, midnight - 2, tomorrow + 2)
        values[field] = [{
            "name": (("Shukla " if index <= 15 else "Krishna ") if field == "tithi" else "")
                    + catalog[(karana_index(index) if field == "karana" else index) - 1],
            "start": iso(start), "end": iso(end),
        } for index, start, end in series if start < tomorrow and end > midnight]
    return values


@lru_cache(maxsize=4096)
def lunar_rise(sunrise, next_sunrise, latitude, longitude):
    """Find a moonrise in the Hindu day, including the hours after civil midnight."""
    status, values = swe.rise_trans(
        sunrise, swe.MOON, swe.BIT_DISC_CENTER | swe.CALC_RISE, (longitude, latitude, 0)
    )
    if status == 0 and sunrise <= values[0] < next_sunrise:
        return values[0]
    return None
