"""Materialize selected legacy lunar calculations into the Maharaj Panchang database."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from astrology.panchang import DEFAULT_PANCHANG_ENGINE
from calendar_db import write_calculations
from legacy_http import calculated_day_key


class CalculationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    timezone: float = Field(ge=-14, le=14, allow_inf_nan=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="JSON array of date, coordinates and UTC offset")
    args = parser.parse_args()
    try:
        requests = TypeAdapter(list[CalculationRequest]).validate_json(args.file.read_bytes())
        targets = {calculated_day_key(item.model_dump(mode="json")): item for item in requests}
        if not targets:
            parser.error("provide at least one calculation request")
        results = [
            (key, DEFAULT_PANCHANG_ENGINE.calculate(item.model_dump(mode="json"))["panchang"])
            for key, item in targets.items()
        ]
        write_calculations(results)
    except (OSError, ValidationError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Stored {len(results)} calculated days")


if __name__ == "__main__":
    main()
