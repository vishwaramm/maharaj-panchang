from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from calendar_db import connect, reference_value, write_calculations, write_days
from legacy_http import calculated_day_key
from main import app
from reviewed_calendar import ReviewedDay


def sample_day():
    """Synthetic source for contract tests only."""
    now = datetime.now(timezone.utc)
    interval = {"name": "Sample", "start": "2026-11-01T04:00:00Z", "end": "2026-11-02T08:00:00Z"}
    return {
        "context": {"date": "2026-11-01", "lat": 40.711, "lng": -74.006, "timezone": "America/New_York",
                    "convention": "amanta", "tradition": "general", "language": "en", "schema": "daily-guide-v1"},
        "source": {"name": "Synthetic test", "version": "1", "url": "https://example.org/test"},
        "reviewedBy": "Test reviewer", "reviewedAt": now - timedelta(days=1), "validUntil": now + timedelta(days=1),
        "calendar": {"sunrise": "2026-11-01T12:00:00Z", "sunset": "2026-11-01T22:00:00Z",
                     "month": "Sample month", "paksha": "Shukla",
                     **{name: [interval] for name in ("tithi", "nakshatra", "yoga", "karana")}},
        "observances": [{"id": "fixture-a", "tag": "fixture", "name": "Sample observance", "date": "2026-11-01",
                         "meaning": "Synthetic data", "sourceUrl": "https://example.org/test", "reviewStatus": "verified",
                         "windows": [{"name": "Sample next-day window", "start": "2026-11-02T12:00:00Z", "end": "2026-11-02T13:00:00Z"}]}],
        "upcoming": [],
    }


class CalendarDatabaseTests(TestCase):
    def setUp(self):
        directory = self.temporary_directory()
        env = patch.dict(os.environ, {"MAHARAJ_PANCHANG_DB": str(Path(directory) / "calendar.sqlite3")})
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(app)

    def temporary_directory(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return directory.name

    def test_seeds_and_migrations(self):
        self.assertEqual(reference_value("guidance.tithi_names")[10], "Ekadashi")
        self.assertEqual(reference_value("guidance.source_url"), "https://github.com/vishwaramm/maharaj-panchang")
        with connect() as connection:
            count = connection.execute("SELECT count(*) FROM cities").fetchone()[0]
            self.assertGreater(count, 1000)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 7)

    def test_reviewed_records_are_context_scoped_and_replace_idempotently(self):
        data = sample_day()
        endpoint = "/api/v1/maharaj-panchang/daily"
        self.assertEqual(self.client.get(endpoint, params=data["context"]).json()["observanceCoverage"], "selected")
        day = ReviewedDay.model_validate(data)
        write_days([day])
        expected = self.client.get(endpoint, params=data["context"])
        self.assertEqual(expected.status_code, 200)
        self.assertEqual(expected.json()["observances"][0]["windows"][0]["start"], "2026-11-02T12:00:00Z")
        self.assertEqual(self.client.get(endpoint, params={**data["context"], "lng": -75}).json()["observanceCoverage"], "selected")
        self.assertEqual(self.client.get(endpoint, params={**data["context"], "date": "2026-11-02"}).json()["observanceCoverage"], "selected")
        self.assertEqual(self.client.get(endpoint, params={**data["context"], "tradition": "unsupported"}).status_code, 422)
        data["upcoming"] = None
        data["observances"] = []
        write_days([ReviewedDay.model_validate(data)])
        self.assertEqual(self.client.get(endpoint, params=data["context"]).json()["observances"], [])
        self.assertIsNone(self.client.get(endpoint, params=data["context"]).json()["upcoming"])
        with connect() as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM reviewed_days").fetchone()[0], 1)

    def test_rejects_unreviewed_inconsistent_or_expired_data(self):
        data = sample_day()
        data["observances"][0]["reviewStatus"] = "draft"
        with self.assertRaises(ValidationError):
            ReviewedDay.model_validate(data)
        data = sample_day()
        data["calendar"]["sunrise"] = "2026-11-02T12:00:00Z"
        with self.assertRaises(ValidationError):
            ReviewedDay.model_validate(data)
        data = sample_day()
        data["validUntil"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        with self.assertRaises(ValidationError):
            ReviewedDay.model_validate(data)

    def test_expired_reviewed_record_stops_serving(self):
        data = sample_day()
        write_days([ReviewedDay.model_validate(data)])
        data["validUntil"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with connect() as connection:
            connection.execute("UPDATE reviewed_days SET payload=?", (json.dumps(data, default=str),))
        self.assertEqual(self.client.get("/api/v1/maharaj-panchang/daily", params=data["context"]).json()["observanceCoverage"], "selected")

    def test_legacy_read_uses_exact_calculation_key(self):
        params = {"date": "2026-11-01", "latitude": 40.7128, "longitude": -74.006, "timezone": -5}
        stored = {"Tithi": [1, [1, 2, 3]]}
        write_calculations([(calculated_day_key(params), stored)])
        with patch("legacy_http.DEFAULT_ASTROLOGY_SERVICE.panchang_engine.calculate", return_value={"panchang": {}}) as calc:
            self.assertEqual(self.client.get("/api/v1/panchang", params=params).json(), stored)
            self.assertEqual(self.client.get("/api/v1/panchang", params={**params, "timezone": -4}).json(), {})
            calc.assert_called_once()

    def test_north_indian_dates_are_calculated_in_each_city(self):
        endpoint = "/api/v1/maharaj-panchang/daily"
        base = {**sample_day()["context"], "convention": "purnimanta"}
        cities = (
            (dict(lat=40.7128, lng=-74.006, timezone="America/New_York"), "2027-10-28", "2027-04-14"),
            (dict(lat=28.6139, lng=77.209, timezone="Asia/Kolkata"), "2027-10-29", "2027-04-15"),
        )
        # Published city calendars are the comparison oracle only.
        for location, diwali, navami in cities:
            for day, expected in ((diwali, "diwali"), (navami, "rama-navami"),
                                  ("2027-03-06", "maha-shivaratri"), ("2027-04-20", "hanuman-jayanti"),
                                  ("2026-12-04", "utpanna-ekadashi"), ("2027-03-21", "holika-dahan"),
                                  ("2027-03-22", "holi")):
                response = self.client.get(endpoint, params={**base, **location, "date": day})
                self.assertEqual(response.status_code, 200)
                result = response.json()
                event = next(item for item in result["observances"] if item["catalogId"] == expected)
                self.assertEqual(event["reviewStatus"], "calculated")
                self.assertEqual(event["windows"], [])
                if expected == "diwali":
                    self.assertEqual(result["calendar"]["month"], "Kartika")

    def test_calculation_supports_coordinates_outside_the_site_city_list(self):
        context = {**sample_day()["context"], "date": "2027-10-28", "lat": 6.8013, "lng": -58.1551,
                   "timezone": "America/Guyana", "convention": "purnimanta"}
        result = self.client.get("/api/v1/maharaj-panchang/daily", params=context).json()
        self.assertEqual(result["context"]["timezone"], "America/Guyana")
        self.assertTrue(result["calendar"]["tithi"])
        self.assertTrue(result["upcoming"])

    def test_added_hindustani_observances_match_published_delhi_dates(self):
        endpoint = "/api/v1/maharaj-panchang/daily"
        context = {**sample_day()["context"], "lat": 28.6139, "lng": 77.209,
                   "timezone": "Asia/Kolkata", "convention": "purnimanta"}
        # Source comparisons: dedicated city calendars for each observance.
        for day, entry in (
            ("2027-02-07", "magha-gupt-navratri"), ("2027-04-07", "chaitra-navratri"),
            ("2027-07-04", "ashadha-gupt-navratri"), ("2027-09-30", "sharad-navratri"),
            ("2027-04-10", "vinayaka-chaturthi"), ("2027-07-22", "sankashti"),
            ("2026-12-01", "kalabhairav-jayanti"), ("2026-12-06", "pradosh-vrat"),
            ("2026-12-21", "pradosh-vrat"), ("2027-04-17", "kamada-ekadashi"),
            ("2028-01-18", "kalashtami"),
        ):
            with self.subTest(day=day, entry=entry):
                response = self.client.get(endpoint, params={**context, "date": day})
                self.assertEqual(response.status_code, 200)
                self.assertIn(entry, [item["catalogId"] for item in response.json()["observances"]])

    def test_mokshada_household_and_gaudiya_split_on_skipped_dwadashi(self):
        endpoint = "/api/v1/maharaj-panchang/daily"
        context = {**sample_day()["context"], "lat": 40.7128, "lng": -74.006,
                   "timezone": "America/New_York", "convention": "purnimanta"}
        for tradition, selected in (("general", "2026-12-19"), ("gaudiya", "2026-12-20")):
            for day in ("2026-12-19", "2026-12-20"):
                response = self.client.get(endpoint, params={**context, "date": day, "tradition": tradition})
                self.assertEqual(response.status_code, 200)
                events = [item["catalogId"] for item in response.json()["observances"]]
                self.assertEqual("mokshada-ekadashi" in events, day == selected)

    def test_all_regular_and_intercalary_ekadashi_names_are_rule_backed(self):
        response = self.client.get("/api/v1/maharaj-panchang/observances")
        expected = set(reference_value("observances.ekadashi_names").values())
        self.assertEqual(len(expected), 26)
        actual = {entry["id"] for entry in response.json() if entry["hasCalculation"]}
        self.assertTrue(expected <= actual)

    def test_intercalary_month_calculates_padmini_and_parama(self):
        context = {**sample_day()["context"], "lat": 17.385, "lng": 78.4867,
                   "timezone": "Asia/Kolkata", "convention": "purnimanta"}
        for day, expected in (("2023-07-29", "padmini-ekadashi"), ("2023-08-11", "parama-ekadashi")):
            response = self.client.get("/api/v1/maharaj-panchang/daily", params={**context, "date": day})
            self.assertEqual(response.status_code, 200)
            self.assertIn(expected, [item["catalogId"] for item in response.json()["observances"]])

    def test_makar_sankranti_uses_the_same_ingress_but_local_observance_dates(self):
        endpoint = "/api/v1/maharaj-panchang/daily"
        base = {**sample_day()["context"], "convention": "purnimanta"}
        cities = [
            ({"lat": 40.7128, "lng": -74.006, "timezone": "America/New_York"}, "2027-01-14", "2027-01-15"),
            ({"lat": 28.6139, "lng": 77.209, "timezone": "Asia/Kolkata"}, "2027-01-15", "2027-01-14"),
        ]
        moments = []
        for location, selected, other in cities:
            for day in (selected, other):
                response = self.client.get(endpoint, params={**base, **location, "date": day})
                self.assertEqual(response.status_code, 200)
                matches = [entry for entry in response.json()["observances"] if entry["catalogId"] == "makara-sankranti"]
                self.assertEqual(len(matches), int(day == selected))
                if matches:
                    self.assertEqual(matches[0]["windows"], [])
                    moments.append(matches[0]["astronomicalEvent"]["at"])
        self.assertEqual(moments[0], moments[1])
        transit = datetime.fromisoformat(moments[0].replace("Z", "+00:00"))
        benchmark = datetime(2027, 1, 14, 15, 44, tzinfo=timezone.utc)
        # Published almanacs and the local Swiss Ephemeris settings can differ
        # by minutes. The comparison checks an astronomical event, not a puja window.
        self.assertLess(abs(transit - benchmark), timedelta(minutes=5))

    def test_vasant_panchami_is_available_for_new_delhi(self):
        params = {**sample_day()["context"], "lat": 28.6139, "lng": 77.209,
                  "timezone": "Asia/Kolkata", "convention": "purnimanta", "date": "2027-02-11"}
        result = self.client.get("/api/v1/maharaj-panchang/daily", params=params).json()
        self.assertIn("vasant-panchami", [event["catalogId"] for event in result["observances"]])
