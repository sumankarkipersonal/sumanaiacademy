"""Timezone handling. Rule: store UTC, convert only at the edges (forms and display)."""
from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

from flask import current_app

COMMON_TIMEZONES = [
    "Europe/London", "Europe/Dublin", "Asia/Kathmandu", "Asia/Kolkata", "Asia/Dubai",
    "Europe/Berlin", "America/New_York", "America/Chicago", "America/Los_Angeles",
    "Australia/Sydney", "Asia/Singapore", "UTC",
]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def utcnow_iso() -> str:
    return utcnow().isoformat(timespec="seconds")


def parse_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@lru_cache(maxsize=1)
def _all_timezones() -> frozenset:
    # available_timezones() walks the tz database on every call; cache it once per process.
    return frozenset(available_timezones())


def is_valid_timezone(name: str) -> bool:
    return name in _all_timezones()


def local_input_to_utc_iso(value: str, tz_name: str | None = None) -> str:
    """Convert an <input type=datetime-local> value entered in tz_name to UTC ISO."""
    tz = ZoneInfo(tz_name or current_app.config["DEFAULT_TIMEZONE"])
    naive = datetime.fromisoformat(value)
    return naive.replace(tzinfo=tz).astimezone(timezone.utc).isoformat(timespec="seconds")


def utc_iso_to_local_input(value: str, tz_name: str | None = None) -> str:
    tz = ZoneInfo(tz_name or current_app.config["DEFAULT_TIMEZONE"])
    return parse_utc(value).astimezone(tz).strftime("%Y-%m-%dT%H:%M")


def format_local(value: str, tz_name: str | None, fmt: str = "%a %d %b %Y, %H:%M") -> str:
    tz_name = tz_name if tz_name and is_valid_timezone(tz_name) else current_app.config["DEFAULT_TIMEZONE"]
    local = parse_utc(value).astimezone(ZoneInfo(tz_name))
    return f"{local.strftime(fmt)} {local.tzname()}"
