"""SQLite persistence owned by the Maharaj Panchang service."""

from __future__ import annotations

import csv
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MIGRATIONS = (
    (
        "CREATE TABLE reference (name TEXT PRIMARY KEY, value TEXT NOT NULL CHECK(json_valid(value)))",
        """CREATE TABLE cities (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, latitude REAL NOT NULL,
            longitude REAL NOT NULL, timezone TEXT NOT NULL
        )""",
        """CREATE TABLE reviewed_days (
            date TEXT NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL,
            timezone TEXT NOT NULL, convention TEXT NOT NULL, tradition TEXT NOT NULL,
            language TEXT NOT NULL, schema_version TEXT NOT NULL,
            payload TEXT NOT NULL CHECK(json_valid(payload)),
            PRIMARY KEY (date, latitude, longitude, timezone, convention, tradition, language, schema_version)
        ) WITHOUT ROWID""",
    ),
    (
        """CREATE TABLE calculated_days (
            date TEXT NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL,
            utc_offset REAL NOT NULL, calculation_version TEXT NOT NULL,
            payload TEXT NOT NULL CHECK(json_valid(payload)),
            PRIMARY KEY (date, latitude, longitude, utc_offset, calculation_version)
        ) WITHOUT ROWID""",
    ),
    (
        """INSERT OR IGNORE INTO reference VALUES
            ('guidance.consultation_email', '"info@thehindusociety.com"'),
            ('guidance.source_url', '"https://github.com/vishwaramm/drikpanchangAPI"')""",
    ),
    (
        """UPDATE reference SET value='"https://github.com/vishwaramm/maharaj-panchang"'
        WHERE name='guidance.source_url' AND value='"https://github.com/vishwaramm/drikpanchangAPI"'""",
    ),
    (
        """CREATE TABLE observance_catalog (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
            tag TEXT NOT NULL, meaning TEXT NOT NULL, practice TEXT NOT NULL
        )""",
        """CREATE TABLE observance_rules (
            catalog_id TEXT NOT NULL REFERENCES observance_catalog(id), tithi INTEGER NOT NULL,
            amanta_month INTEGER, anchor TEXT NOT NULL, source_url TEXT NOT NULL,
            PRIMARY KEY (catalog_id, tithi)
        ) WITHOUT ROWID""",
    ),
    (),
    (
        """CREATE TABLE solar_observance_rules (
            catalog_id TEXT PRIMARY KEY REFERENCES observance_catalog(id),
            sidereal_sign INTEGER NOT NULL CHECK(sidereal_sign BETWEEN 0 AND 11),
            assignment TEXT NOT NULL,
            source_url TEXT NOT NULL
        ) WITHOUT ROWID""",
        """INSERT INTO solar_observance_rules VALUES (
            'makara-sankranti', 9, 'daylight_or_next_sunrise',
            'https://www.drikpanchang.com/sankranti/makar-sankranti-date-time.html'
        )""",
    ),
)


def database_path() -> Path:
    return Path(os.environ.get("MAHARAJ_PANCHANG_DB", ROOT / "var" / "maharaj-panchang.sqlite3")).resolve()


def seed_observances(connection):
    entries = json.loads((ROOT / "seeds/observance-catalog.json").read_text(encoding="utf-8"))
    rules = json.loads((ROOT / "seeds/observance-rules.json").read_text(encoding="utf-8"))
    connection.executemany(
        """INSERT INTO observance_catalog VALUES (:id,:name,:kind,:tag,:meaning,:practice)
           ON CONFLICT(id) DO UPDATE SET name=excluded.name, kind=excluded.kind, tag=excluded.tag,
           meaning=excluded.meaning, practice=excluded.practice""",
        entries,
    )
    connection.executemany(
        """INSERT INTO observance_rules VALUES (:id,:tithi,:month,:anchor,:source)
           ON CONFLICT(catalog_id,tithi) DO UPDATE SET amanta_month=excluded.amanta_month,
           anchor=excluded.anchor, source_url=excluded.source_url""",
        rules,
    )
    names = (ROOT / "seeds/ekadashi-names.json").read_text(encoding="utf-8")
    connection.execute(
        "INSERT INTO reference VALUES ('observances.ekadashi_names',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
        (names,),
    )
    connection.execute(
        """UPDATE reference SET value=json_set(value, '$.convention', json('["amanta","purnimanta"]'))
           WHERE name='daily.supported' AND json_extract(value, '$.convention')='amanta'"""
    )
    connection.execute(
        """UPDATE reference SET value=json_set(value, '$.tradition', json('["general","gaudiya"]'))
           WHERE name='daily.supported' AND json_extract(value, '$.tradition')='general'"""
    )


@lru_cache(maxsize=8)
def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as connection, connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError("Maharaj Panchang database schema is newer than this API")
        for index in range(version, len(MIGRATIONS)):
            for statement in MIGRATIONS[index]:
                connection.execute(statement)
            if index == 0:
                reference = json.loads((ROOT / "seeds/reference.json").read_text(encoding="utf-8"))
                connection.executemany("INSERT INTO reference VALUES (?, ?)", (
                    (name, json.dumps(value, ensure_ascii=False)) for name, value in reference.items()
                ))
                with (ROOT / "drik-panchanga/cities.csv").open(encoding="utf-8") as city_file:
                    connection.executemany(
                        "INSERT INTO cities(name, latitude, longitude, timezone) VALUES (?, ?, ?, ?)",
                        (row for row in csv.reader(city_file, delimiter=":") if len(row) == 4),
                    )
            if index == 5:
                seed_observances(connection)
            connection.execute(f"PRAGMA user_version={index + 1}")


@contextmanager
def connect():
    path = database_path()
    initialize(path)
    with closing(sqlite3.connect(path, timeout=5)) as connection, connection:
        yield connection


def reference_value(name: str):
    with connect() as connection:
        row = connection.execute("SELECT value FROM reference WHERE name=?", (name,)).fetchone()
    if row is None:
        raise KeyError(name)
    return json.loads(row[0])


def iter_cities():
    with connect() as connection:
        yield from connection.execute("SELECT name, latitude, longitude, timezone FROM cities ORDER BY id")


def context_key(context):
    return (context.date.isoformat(), context.lat, context.lng, context.timezone, context.convention,
            context.tradition, context.language, context.schema_version)


def read_day(context):
    with connect() as connection:
        row = connection.execute(
            """SELECT payload FROM reviewed_days WHERE date=? AND latitude=? AND longitude=?
            AND timezone=? AND convention=? AND tradition=? AND language=? AND schema_version=?""",
            context_key(context),
        ).fetchone()
    return json.loads(row[0]) if row else None


def write_days(days):
    with connect() as connection:
        connection.executemany(
            """INSERT INTO reviewed_days VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT DO UPDATE SET payload=excluded.payload""",
            ((*context_key(day.context), day.model_dump_json(by_alias=True)) for day in days),
        )


def read_calculation(key):
    with connect() as connection:
        row = connection.execute(
            """SELECT payload FROM calculated_days WHERE date=? AND latitude=? AND longitude=?
            AND utc_offset=? AND calculation_version=?""",
            key,
        ).fetchone()
    return json.loads(row[0]) if row else None


def write_calculations(rows):
    with connect() as connection:
        connection.executemany(
            "INSERT INTO calculated_days VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET payload=excluded.payload",
            ((*key, json.dumps(value)) for key, value in rows),
        )
