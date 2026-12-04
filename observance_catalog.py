"""Resolve sourced observance rules against astronomical intervals."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from calendar_astronomy import RULESET, instant, intervals, iso, julian, lunar_months, lunar_rise, normalized_calendar, solar_day
from calendar_db import connect, reference_value
from ekadashi import fasting_day


def catalog():
    with connect() as connection:
        return [{
            "id": entry_id, "name": name, "kind": kind, "tag": tag,
            "meaning": meaning, "practice": practice, "hasCalculation": bool(calculated),
        } for entry_id, name, kind, tag, meaning, practice, calculated in connection.execute(
            """SELECT id, name, kind, tag, meaning, practice,
               EXISTS(SELECT 1 FROM observance_rules WHERE catalog_id=observance_catalog.id)
                   OR EXISTS(SELECT 1 FROM reference, json_each(reference.value) AS names
                             WHERE reference.name='observances.ekadashi_names' AND names.value=observance_catalog.id)
                   OR EXISTS(SELECT 1 FROM solar_observance_rules WHERE catalog_id=observance_catalog.id)
               FROM observance_catalog ORDER BY name"""
        )]


def timing_overlap(start, end, left, right):
    return max(0, min(right, end) - max(left, start))


def resolve_date(rule, start, end, solar, zone, moonrise):
    first = instant(start).astimezone(zone).date() - timedelta(days=1)
    final = instant(end).astimezone(zone).date()
    ranked = []
    skipped_anchor = None
    while first <= final:
        try:
            rise, setting = solar(first)
            if rule == "sunrise_unique":
                score = int(start <= rise < end)
            elif rule == "navratri":
                # Ghatasthapana is a morning observance. Include Pratipada beginning
                # after sunrise, even when it is gone by the next sunrise.
                score = timing_overlap(start, end, rise, rise + (setting - rise) / 3)
            elif rule == "moonrise":
                next_rise, _ = solar(first + timedelta(days=1))
                moon = moonrise(rise, next_rise)
                score = int(moon is not None and start <= moon < end)
                if moon is not None and moon >= end and skipped_anchor is None:
                    skipped_anchor = first
            elif rule == "purvahna":
                daylight = setting - rise
                score = timing_overlap(start, end, rise + daylight * .2, rise + daylight * .4)
            elif rule == "madhyahna":
                daylight = setting - rise
                score = timing_overlap(start, end, rise + daylight * .4, rise + daylight * .6)
                if score and start <= rise + daylight / 2 < end:
                    score += 1
            else:
                next_rise, _ = solar(first + timedelta(days=1))
                night = next_rise - setting
                if rule in ("pradosha", "pradosh_vrat", "kalashtami"):
                    # Bhadra can alter the Holika worship window without changing
                    # the unique Pradosha civil-date assignment.
                    pradosha_end = setting + night / 5
                    if rule == "kalashtami":
                        score = int(start <= pradosha_end and end >= pradosha_end + 24 / 1440)
                        if not score and timing_overlap(start, end, setting, next_rise) > 0:
                            # A short Ashtami on the following evening moves the observance
                            # to the night on which Ashtami begins.
                            score = .5 if setting <= start < next_rise else 0
                    else:
                        score = timing_overlap(start, end, setting, pradosha_end)
                    if rule == "pradosh_vrat" and setting >= end and skipped_anchor is None:
                        skipped_anchor = first
                elif rule == "nishita":
                    score = timing_overlap(start, end, setting + night * 7 / 15, setting + night * 8 / 15)
                else:
                    raise RuntimeError("Unsupported observance anchor")
            if score > 0:
                ranked.append((score, first))
        except ValueError:
            pass
        first += timedelta(days=1)
    if rule in ("navratri", "pradosh_vrat", "moonrise"):
        return min((day for _, day in ranked), default=skipped_anchor)
    if rule == "kalashtami":
        return max(ranked, default=(0, None))[1]
    if rule == "madhyahna" and sum(score >= 1 for score, _ in ranked) == 1:
        return max(ranked)[1]
    # Ambiguous repeated sunrises and overlapping civil-day windows require a reviewed decision.
    return ranked[0][1] if len(ranked) == 1 else None



def solar_observances(first, horizon, midnight, solar, zone, rules):
    # Begin before the requested date to include an ingress assigned to the
    # next local sunrise. The initial truncated interval is not an ingress.
    signs = iter(intervals("solar_sign", midnight - 2, midnight + 62))
    next(signs)
    for sign, ingress, _ in signs:
        for entry_id, name, tag, kind, meaning, practice, target, assignment, source in rules:
            if sign - 1 != target or assignment != "daylight_or_next_sunrise":
                continue
            day = instant(ingress).astimezone(zone).date()
            try:
                _, sunset = solar(day)
                if ingress >= sunset:
                    day += timedelta(days=1)
                    solar(day)
            except ValueError:
                continue
            if first <= day <= horizon:
                yield {
                    "id": f"{entry_id}:{day}", "catalogId": entry_id, "name": name,
                    "tag": tag, "kind": kind, "date": day.isoformat(), "meaning": meaning,
                    "practice": practice, "reviewStatus": "calculated", "sourceUrl": source,
                    "astronomicalEvent": {"name": "Sun enters sidereal Makara", "at": iso(ingress)},
                    "windows": [],
                }


def calculate_day(context):
    zone = ZoneInfo(context.timezone)
    first = context.date
    horizon = first + timedelta(days=60)
    midnight = julian(datetime.combine(first, time.min, zone))
    tithis = list(intervals("tithi", midnight - 40, midnight + 101))
    months = list(lunar_months(tithis))

    def solar(day):
        return solar_day(day, context.lat, context.lng, zone)

    calendar = normalized_calendar(context, solar, tithis, months)
    with connect() as connection:
        rules = connection.execute(
            """SELECT c.id, c.name, c.tag, c.kind, c.meaning, c.practice,
                      r.tithi, r.amanta_month, r.anchor, r.source_url
               FROM observance_rules r JOIN observance_catalog c ON c.id=r.catalog_id"""
        ).fetchall()
        solar_rules = connection.execute(
            """SELECT c.id,c.name,c.tag,c.kind,c.meaning,c.practice,r.sidereal_sign,r.assignment,r.source_url
               FROM solar_observance_rules r JOIN observance_catalog c ON c.id=r.catalog_id"""
        ).fetchall()
        names = {row[0]: row[1:] for row in connection.execute(
            "SELECT id,name,meaning,practice FROM observance_catalog"
        )}
    ekadashi_names = reference_value("observances.ekadashi_names")
    events = list(solar_observances(first, horizon, midnight, solar, zone, solar_rules))
    for index, start, end in tithis:
        if end < midnight - 2 or start > midnight + 62:
            continue
        _, _, month, adhika = next(record for record in months if record[0] <= (start + end) / 2 < record[1])
        for entry_id, name, tag, kind, meaning, practice, tithi, month_filter, anchor, source in rules:
            if tithi != index or (month_filter is not None and (adhika or month_filter != month)):
                continue
            try:
                if anchor == "ekadashi":
                    tradition = context.tradition if entry_id == "ekadashi" else "general"
                    day = fasting_day(start, end, index, solar, zone, tradition, tithis)
                    if entry_id == "ekadashi" and tradition == "gaudiya":
                        source = "https://www.gopal.home.sk/gcal/docs/GCalVaisnavaCalculation.pdf"
                else:
                    day = resolve_date(
                        anchor, start, end, solar, zone,
                        lambda rise, next_rise: lunar_rise(rise, next_rise, context.lat, context.lng),
                    )
            except ValueError:
                continue
            if day is not None and entry_id == "holi":
                day += timedelta(days=1)
            if day is None or not first <= day <= horizon:
                continue
            if entry_id == "ekadashi":
                entry_id = ekadashi_names[f"{13 if adhika else month}:{index}"]
                name, meaning, practice = names[entry_id]
                if context.tradition == "gaudiya":
                    name += " (Gaudiya)"
            events.append({
                "id": f"{entry_id}:{day}", "catalogId": entry_id, "name": name, "tag": tag, "kind": kind,
                "date": day.isoformat(), "meaning": meaning, "practice": practice,
                "reviewStatus": "calculated", "sourceUrl": source, "windows": [],
            })
    # The annual celebration is the relevant card when it coincides with its monthly form.
    for annual, monthly in (("maha-shivaratri", "masik-shivaratri"),
                            ("kalabhairav-jayanti", "kalashtami"), ("ganesh-chaturthi", "vinayaka-chaturthi")):
        dates = {item["date"] for item in events if item["catalogId"] == annual}
        events = [item for item in events if item["catalogId"] != monthly or item["date"] not in dates]
    events = list({item["id"]: item for item in events}.values())
    events.sort(key=lambda item: (item["date"], item["kind"] == "vrat", item["name"]))
    return {
        "calendar": calendar, "source": {
            "name": "Maharaj Panchang", "version": RULESET,
            "url": "https://github.com/vishwaramm/maharaj-panchang",
        },
        "observances": [item for item in events if item["date"] == first.isoformat()],
        "upcoming": [item for item in events if item["date"] > first.isoformat()][:40],
        "observanceCoverage": "selected",
    }
