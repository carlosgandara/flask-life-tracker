# app/validators/reminders.py
import re
from datetime import date, time

from ..services.recurrence import REPEAT_UNITS
from .money import financial_fields

CATEGORIES = {"personal": "Personal", "work": "Work", "bill": "Bills", "other": "Other"}
TITLE_LIMIT = 120
NOTES_LIMIT = 4000
FIELDS = ("title", "scheduled_date", "scheduled_time", "category", "notes")
REPEAT_FIELDS = ("repeat_unit", "repeat_interval", "repeat_until")
FINANCIAL_FIELDS = ("expected_cents", "obligation_cents", "currency")


def parse_date(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError
    return date.fromisoformat(value)


def validate_reminder(form, occurrence_only=False):
    values = {key: form.get(key, "").strip() for key in (*FIELDS, *REPEAT_FIELDS, *FINANCIAL_FIELDS)}
    errors = {}
    if not 1 <= len(values["title"]) <= TITLE_LIMIT:
        errors["title"] = f"Enter a title of 1–{TITLE_LIMIT} characters."
    try:
        scheduled_date = parse_date(values["scheduled_date"])
    except ValueError:
        scheduled_date = None
        errors["scheduled_date"] = "Enter a valid scheduled date."
    scheduled_time = None
    if values["scheduled_time"]:
        try:
            if not re.fullmatch(r"[0-9]{2}:[0-9]{2}", values["scheduled_time"]):
                raise ValueError
            scheduled_time = time.fromisoformat(values["scheduled_time"])
        except ValueError:
            errors["scheduled_time"] = "Enter a valid time."
    if values["category"] and values["category"] not in CATEGORIES:
        errors["category"] = "Choose a listed category."
    if len(values["notes"]) > NOTES_LIMIT:
        errors["notes"] = f"Use {NOTES_LIMIT} characters or fewer."
    recurrence = {}
    if not occurrence_only:
        unit = values["repeat_unit"]
        interval, until = 1, None
        if unit:
            if unit not in REPEAT_UNITS:
                errors["repeat_unit"] = "Choose a listed repeat unit."
            raw_interval = values["repeat_interval"] or "1"
            if re.fullmatch(r"[0-9]{1,3}", raw_interval) and 1 <= int(raw_interval) <= 365:
                interval = int(raw_interval)
            else:
                errors["repeat_interval"] = "Enter a repeat interval from 1 to 365."
            if values["repeat_until"]:
                try:
                    until = parse_date(values["repeat_until"])
                    if scheduled_date and until < scheduled_date:
                        raise ValueError
                except ValueError:
                    errors["repeat_until"] = "Enter an end date on or after the scheduled date."
        recurrence = {"repeat_unit": unit or None, "repeat_interval": interval, "repeat_until": until}
        if any(field in form for field in FINANCIAL_FIELDS):
            recurrence.update(financial_fields(values, errors))
    if errors:
        return None, values, errors
    return {
        "title": values["title"],
        "scheduled_date": scheduled_date,
        "scheduled_time": scheduled_time,
        "category": values["category"] or None,
        "notes": values["notes"] or None,
        **recurrence,
    }, values, errors
