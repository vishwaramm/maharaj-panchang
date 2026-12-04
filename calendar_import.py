"""Import authorized, independently reviewed calendar snapshots from JSON."""

import argparse
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from calendar_db import context_key, write_days
from reviewed_calendar import ReviewedDay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="JSON array of reviewed calendar records")
    parser.add_argument("--check", action="store_true", help="validate without publishing records")
    args = parser.parse_args()
    try:
        days = TypeAdapter(list[ReviewedDay]).validate_json(args.file.read_bytes())
        keys = {context_key(day.context) for day in days}
        if not days or len(keys) != len(days):
            parser.error("provide a nonempty batch without duplicate daily contexts")
        if not args.check:
            write_days(days)
    except (OSError, ValidationError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"{'Validated' if args.check else 'Published'} {len(days)} reviewed records")


if __name__ == "__main__":
    main()
