#!/usr/bin/env python3
"""Integrity + honesty validator for the recognised-sponsor mirror.

Self-contained (Python standard library only, no network access). It checks that
the three published files agree with one another and still carry the promises
this repo makes to the people who rely on it:

  * ``sponsors.json`` parses; has an ISO ``asOfDate``, an integer ``count`` and a
    ``sponsors`` array, and ``count == len(sponsors)``.
  * Every sponsor has a non-empty ``name`` and an 8-digit numeric ``kvk`` string
    (KvK numbers can carry leading zeros, so they must stay strings).
  * ``sponsors.csv`` parses as RFC-4180, its header is exactly ``name,kvk`` and it
    has one data row per JSON sponsor.
  * The CSV and the JSON describe the *same multiset* of ``(name, kvk)`` rows — no
    row is added, dropped or altered between the two formats.
  * ``README.md`` still states the same as-of date and count, keeps the honest
    "licensed to sponsor is not the same as a role sponsoring you" caveat, and
    still points readers to the searchable version on well-landed.com.

The actual data *refresh* (new companies appearing on or leaving the IND register)
is produced upstream by WellLanded's pipeline and pushed here — this script never
fetches or invents data, it only guards what has already been committed. It exits
non-zero on any inconsistency so CI blocks a broken or dishonest publish.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
JSON_PATH = REPO_ROOT / "sponsors.json"
CSV_PATH = REPO_ROOT / "sponsors.csv"
README_PATH = REPO_ROOT / "README.md"

KVK_RE = re.compile(r"^\d{8}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# If the mirror has not been refreshed in this many days, emit a (non-fatal)
# warning: the upstream refresh pipeline may be stalled. Freshness is what keeps
# this dataset trustworthy, so a stale snapshot is worth surfacing.
STALE_AFTER_DAYS = 75

errors: list[str] = []


def fail(message: str) -> None:
    errors.append(message)


def format_count(count: int) -> str:
    """12883 -> '12,883' (matches the README's thousands separators)."""
    return f"{count:,}"


def load_json() -> dict:
    try:
        return json.loads(JSON_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail(f"{JSON_PATH.name} is missing")
    except json.JSONDecodeError as exc:
        fail(f"{JSON_PATH.name} is not valid JSON: {exc}")
    return {}


def check_json(payload: dict) -> tuple[list[tuple[str, str]], str, int]:
    """Validate the JSON shape; return (rows, as_of_date, count)."""
    sponsors = payload.get("sponsors")
    if not isinstance(sponsors, list) or not sponsors:
        fail("sponsors.json: 'sponsors' must be a non-empty array")
        return [], "", 0

    as_of = payload.get("asOfDate", "")
    if not isinstance(as_of, str) or not ISO_DATE_RE.match(as_of):
        fail(f"sponsors.json: 'asOfDate' must be ISO YYYY-MM-DD, got {as_of!r}")

    count = payload.get("count")
    if count != len(sponsors):
        fail(f"sponsors.json: 'count' ({count}) != number of sponsors ({len(sponsors)})")

    source = payload.get("source", "")
    if "ind.nl" not in str(source):
        fail("sponsors.json: 'source' should point at the official IND register (ind.nl)")

    searchable = payload.get("searchable", "")
    if "well-landed.com/visa-sponsorship/netherlands" not in str(searchable):
        fail("sponsors.json: 'searchable' should link to well-landed.com/visa-sponsorship/netherlands")

    rows: list[tuple[str, str]] = []
    bad_kvk = 0
    empty_name = 0
    for entry in sponsors:
        name = entry.get("name") if isinstance(entry, dict) else None
        kvk = entry.get("kvk") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name.strip():
            empty_name += 1
            name = name if isinstance(name, str) else ""
        if not isinstance(kvk, str) or not KVK_RE.match(kvk):
            bad_kvk += 1
            kvk = str(kvk)
        rows.append((name, kvk))
    if empty_name:
        fail(f"sponsors.json: {empty_name} sponsor(s) have an empty name")
    if bad_kvk:
        fail(f"sponsors.json: {bad_kvk} sponsor(s) have a KvK that is not an 8-digit string")

    return rows, as_of if isinstance(as_of, str) else "", len(sponsors)


def check_csv(json_rows: list[tuple[str, str]]) -> None:
    try:
        text = CSV_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        fail(f"{CSV_PATH.name} is missing")
        return

    reader = csv.reader(text.splitlines())
    try:
        header = next(reader)
    except StopIteration:
        fail("sponsors.csv is empty")
        return
    if header != ["name", "kvk"]:
        fail(f"sponsors.csv: header must be ['name', 'kvk'], got {header}")

    csv_rows = [(row[0], row[1]) for row in reader if len(row) == 2]
    if len(csv_rows) != len(json_rows):
        fail(f"sponsors.csv has {len(csv_rows)} rows; sponsors.json has {len(json_rows)}")

    if Counter(csv_rows) != Counter(json_rows):
        only_csv = Counter(csv_rows) - Counter(json_rows)
        only_json = Counter(json_rows) - Counter(csv_rows)
        sample_csv = list(only_csv)[:3]
        sample_json = list(only_json)[:3]
        fail(
            "sponsors.csv and sponsors.json describe different rows. "
            f"Example rows only in CSV: {sample_csv}; only in JSON: {sample_json}"
        )


def check_readme(as_of: str, count: int) -> None:
    try:
        readme = README_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        fail(f"{README_PATH.name} is missing")
        return

    if as_of and as_of not in readme:
        fail(f"README.md does not mention the as-of date {as_of}")

    formatted = format_count(count)
    if formatted not in readme:
        fail(f"README.md does not mention the sponsor count {formatted}")

    # Honesty caveat must survive every rewrite. Tolerate wording/markdown changes
    # but require the core "licensed, not guaranteed" idea to be present.
    plain = readme.replace("*", "").lower()
    if "licensed" not in plain or "does not mean" not in plain:
        fail("README.md is missing the honest 'licensed to sponsor != a role sponsors you' caveat")

    if "well-landed.com/visa-sponsorship/netherlands" not in readme:
        fail("README.md is missing the link to the searchable version on well-landed.com")


def report_freshness(as_of: str) -> None:
    if not as_of or not ISO_DATE_RE.match(as_of):
        return
    try:
        as_of_date = dt.date.fromisoformat(as_of)
    except ValueError:
        return
    age_days = (dt.date.today() - as_of_date).days
    print(f"Data as of {as_of} ({age_days} days old).")
    if age_days > STALE_AFTER_DAYS:
        # GitHub Actions annotation — surfaced but non-fatal.
        print(
            f"::warning::Register snapshot is {age_days} days old "
            f"(> {STALE_AFTER_DAYS}); the upstream refresh may be stalled."
        )


def main() -> int:
    payload = load_json()
    if payload:
        rows, as_of, count = check_json(payload)
        if rows:
            check_csv(rows)
            check_readme(as_of, count)
            report_freshness(as_of)

    if errors:
        print(f"\nFAILED: {len(errors)} data-integrity check(s) did not pass:\n")
        for message in errors:
            print(f"  - {message}")
        return 1

    print("OK: sponsors.csv, sponsors.json and README.md are consistent and honest.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
