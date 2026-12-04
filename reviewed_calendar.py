"""Validate and serve explicitly reviewed calendar records. No date inference."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone as tz
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import swisseph as swe

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from pydantic import field_validator, model_validator
from urllib.parse import urlsplit

from calendar_db import read_day, reference_value
from observance_catalog import calculate_day, catalog

router = APIRouter(tags=["Maharaj Panchang calendar"])
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Context(Record):
    date: date
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
    timezone: Text
    convention: Text
    tradition: Text
    language: Text
    schema_version: Text = Field(alias="schema")

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            if "/" not in value:
                raise ValueError("provide an IANA timezone")
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("unknown IANA timezone") from exc
        return value

    @model_validator(mode="after")
    def supported_context(self):
        supported = reference_value("daily.supported")
        context = self.model_dump(by_alias=True)
        if any(context[key] not in (value if isinstance(value, list) else [value])
               for key, value in supported.items()):
            raise ValueError("unsupported calendar context")
        return self


def https_url(value):
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise ValueError("provide a source HTTPS URL")
    return value


class Source(Record):
    name: Text
    version: Text
    url: Text
    _url = field_validator("url")(https_url)


class Interval(Record):
    name: Text
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError("interval end must follow start")
        return self


class Calendar(Record):
    sunrise: AwareDatetime
    sunset: AwareDatetime
    month: Text
    paksha: Text
    tithi: list[Interval] = Field(min_length=1, max_length=8)
    nakshatra: list[Interval] = Field(min_length=1, max_length=8)
    yoga: list[Interval] = Field(min_length=1, max_length=8)
    karana: list[Interval] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def valid_calendar(self):
        if self.paksha not in ("Shukla", "Krishna") or self.sunset <= self.sunrise:
            raise ValueError("invalid paksha or solar day")
        for values in (self.tithi, self.nakshatra, self.yoga, self.karana):
            if any(a.end != b.start for a, b in zip(values, values[1:])):
                raise ValueError("calendar intervals must be ordered and contiguous")
            if not any(item.start <= self.sunrise < item.end for item in values):
                raise ValueError("calendar intervals must cover sunrise")
        return self


class Occurrence(Record):
    id: Text
    tag: Text
    name: Text
    date: date
    meaning: Text
    sourceUrl: Text
    reviewStatus: Text
    windows: list[Interval] = Field(max_length=8)
    _url = field_validator("sourceUrl")(https_url)

    @field_validator("reviewStatus")
    @classmethod
    def verified_only(cls, value):
        if value != "verified":
            raise ValueError("occurrences must be explicitly verified")
        return value


class ReviewedDay(Record):
    context: Context
    source: Source
    calendar: Calendar
    reviewedBy: Text
    reviewedAt: AwareDatetime
    validUntil: AwareDatetime
    observances: list[Occurrence] | None = Field(max_length=40)
    upcoming: list[Occurrence] | None = Field(max_length=40)

    @model_validator(mode="after")
    def check_context(self):
        zone = ZoneInfo(self.context.timezone)
        selected = self.context.date
        if any(value.astimezone(zone).date() != selected for value in (self.calendar.sunrise, self.calendar.sunset)):
            raise ValueError("sunrise and sunset must match the requested civil date")
        now = datetime.now(tz.utc)
        if not self.reviewedAt <= now < self.validUntil:
            raise ValueError("the record must be reviewed and currently valid")
        if any(item.date != selected for item in self.observances or ()):
            raise ValueError("daily occurrences must match the requested date")
        if any(not timedelta(0) < item.date - selected <= timedelta(days=365) for item in self.upcoming or ()):
            raise ValueError("upcoming occurrences must follow the requested date")
        ids = [item.id for item in (self.observances or []) + (self.upcoming or [])]
        if len(set(ids)) != len(ids):
            raise ValueError("occurrence IDs must be unique")
        return self


@router.get("/api/v1/maharaj-panchang/daily")
def daily(date: date, lat: float, lng: float, timezone: str, convention: str,
          tradition: str, language: str, schema: str = Query(...)):
    try:
        context = Context(date=date, lat=lat, lng=lng, timezone=timezone, convention=convention,
                          tradition=tradition, language=language, schema_version=schema)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid or unsupported calendar context") from exc
    payload = read_day(context)
    if payload is not None:
        try:
            return ReviewedDay.model_validate(payload).model_dump(mode="json", by_alias=True)
        except ValidationError:
            # A lapsed astronomical snapshot does not invalidate a separate reference entry.
            pass
    if not 1900 <= context.date.year <= 2099:
        raise HTTPException(422, "Calculation dates must be between 1900 and 2099")
    try:
        calculated = calculate_day(context)
    except (ValueError, StopIteration, swe.Error) as exc:
        raise HTTPException(404, "Local astronomical data unavailable for this context") from exc
    return {
        "context": context.model_dump(mode="json", by_alias=True),
        "validUntil": (datetime.now(tz.utc) + timedelta(hours=6)).isoformat(),
        **calculated,
    }


@router.get("/api/v1/maharaj-panchang/observances")
def observance_catalog():
    return catalog()
