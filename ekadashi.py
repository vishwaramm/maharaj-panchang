"""Ekadashi civil-date rules for household and Gaudiya calendar profiles."""

from datetime import timedelta

from calendar_astronomy import angular_index, instant


def fasting_day(start, end, index, solar, zone, tradition, tithis):
    day = instant(start).astimezone(zone).date()
    # Find the first local sunrise at or after the start of the eleventh tithi.
    rise, _ = solar(day)
    if rise < start:
        day += timedelta(days=1)
        rise, _ = solar(day)
    plus = timedelta(days=1)
    next_rise, _ = solar(day + plus)
    previous, _ = solar(day - plus)
    at_sunrise = rise < end
    if tradition != "gaudiya":
        # A household can use the previous Dashami-mixed day when the sole
        # Ekadashi sunrise is followed by a sunrise that has skipped Dwadashi.
        if at_sunrise and next_rise >= end and angular_index(next_rise, "tithi") == index + 2:
            if angular_index(previous, "tithi") == index - 1:
                return day - plus
        return day

    if not at_sunrise:
        return day if angular_index(rise, "tithi") == index + 1 else None

    # Repeated Ekadashi at sunrise is observed at the second sunrise.
    if next_rise < end:
        return day + plus
    next_tithi = angular_index(next_rise, "tithi")
    if next_tithi != index + 1:
        # Trisprsha can keep a pure Ekadashi when Dwadashi skips sunrise.
        return day if start <= rise - 96 / 1440 else None

    third_rise, _ = solar(day + 2 * plus)
    next_setting = solar(day + plus)[1]
    if index == 11:
        star = angular_index(next_rise, "nakshatra")
        if (star in (4, 7, 8, 22) and star == angular_index(third_rise, "nakshatra")
                and (star == 22 or angular_index(next_setting, "tithi") == index + 1)):
            return day + plus
    if angular_index(third_rise, "tithi") == index + 1:
        return day + plus
    # Pakshavardhini: check for two sunrises in the next full/new moon tithi.
    terminal = 15 if index == 11 else 30
    full = next(((left, right) for tithi, left, right in tithis if tithi == terminal and left >= end), None)
    if full:
        first = instant(full[0]).astimezone(zone).date()
        first_rise, _ = solar(first)
        if first_rise < full[0]:
            first += plus
        second_rise, _ = solar(first + plus)
        if second_rise < full[1]:
            return day + plus

    return day + plus if start > rise - 96 / 1440 else day
