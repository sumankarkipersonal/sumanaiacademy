"""Generate a cohort's live-session schedule from its course template.

Template = weekdays (Mon=0 … Sun=6) + start time + duration + number of weeks, all in
the platform time zone. Converting each occurrence to UTC individually means a
schedule that crosses a daylight-saving change keeps its local wall-clock time
(e.g. 7 PM stays 7 PM UK time before and after the clocks change).
"""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAY_PLURALS = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"]


def parse_weekdays(value: str) -> list[int]:
    days = sorted({int(x) for x in (value or "").split(",") if x.strip().isdigit() and 0 <= int(x) <= 6})
    return days


TZ_LABELS = {"Europe/London": "UK time", "Asia/Kathmandu": "Nepal time", "Asia/Kolkata": "IST"}


def describe_template(course, tz_name: str | None = None) -> str:
    days = parse_weekdays(course["tpl_weekdays"])
    if not days:
        return ""
    names = " & ".join(WEEKDAY_PLURALS[d] for d in days)
    start = datetime.strptime(course["tpl_start_time"], "%H:%M")
    end = start + timedelta(minutes=course["tpl_duration_minutes"])
    fmt = lambda t: t.strftime("%I:%M %p").lstrip("0")  # portable; "%-I" is glibc-only
    if tz_name is None:
        from flask import current_app
        tz_name = current_app.config["DEFAULT_TIMEZONE"]
    zone = TZ_LABELS.get(tz_name, tz_name)
    return f"Live online classes: {names}, {fmt(start)}–{fmt(end)} {zone}, for {course['tpl_weeks']} weeks"


def generate_occurrences(start_date: date, weekdays: list[int], start_time: str, duration_minutes: int,
                         weeks: int, tz_name: str) -> list[tuple[str, str]]:
    """Return [(starts_at_utc_iso, ends_at_utc_iso)] for weeks × len(weekdays) classes,
    taking the first matching weekdays on or after start_date."""
    if not weekdays or weeks < 1 or duration_minutes < 1:
        return []
    tz = ZoneInfo(tz_name)
    hh, mm = (int(x) for x in start_time.split(":"))
    target, out, day = weeks * len(weekdays), [], start_date
    while len(out) < target:
        if day.weekday() in weekdays:
            local = datetime.combine(day, time(hh, mm), tz)
            out.append((local.astimezone(timezone.utc).isoformat(timespec="seconds"),
                        (local + timedelta(minutes=duration_minutes)).astimezone(timezone.utc).isoformat(timespec="seconds")))
        day += timedelta(days=1)
    return out
