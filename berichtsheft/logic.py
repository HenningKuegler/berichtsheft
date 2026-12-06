"""Domain logic: validation, intervals, current & missing reports, defaults."""

from __future__ import annotations

import calendar
from datetime import date, timedelta

INTERVALS = {
    "other": "anderes",
    "daily": "täglich",
    "weekly": "wöchentlich",
    "monthly": "monatlich",
}

PDF_MODES = {"a4": "A4-Seiten", "pageless": "Endlos (ohne Seitenumbruch)"}

# Placement of the signature image in the PDF: (min, max)
SIGNATURE_LIMITS = {
    "signature_scale": (10, 400),  # percent
    "signature_rotation": (-180, 180),  # degrees, clockwise
    "signature_offset_x": (-60, 60),  # mm, to the right
    "signature_offset_y": (-30, 30),  # mm, upwards
}

REPORT_INT_FIELDS =("nummer", "ausbildungswoche", "jahr", "kalenderwoche")
REPORT_FIELDS = (
    *REPORT_INT_FIELDS,
    "datum_start",
    "datum_ende",
    "department_id",
    "betrieb",
    "schule",
    "fertig",
    "eingereicht_bei",
    "unterschrieben",
)

FIELD_LABELS = {
    "nummer": "Nummer",
    "ausbildungswoche": "Ausbildungswoche",
    "jahr": "Jahr",
    "kalenderwoche": "Kalenderwoche",
    "datum_start": "Vom",
    "datum_ende": "Bis",
}


class ValidationError(Exception):
    def __init__(self, errors: dict):
        super().__init__("Ungültige Eingaben")
        self.errors = errors


def parse_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


################################################################################
# Date helpers
################################################################################


def week_monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def week_friday(d: date) -> date:
    return week_monday(d) + timedelta(days=4)


def month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def next_month(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def count_week_numbers(start: date, end: date) -> int:
    """Count the week numbers from the start date to the end date."""
    if end < start:
        return 0
    return (week_monday(end) - week_monday(start)).days // 7 + 1


def count_months(start: date, end: date) -> int:
    """Count the number of months between the given start and end date."""
    if end < start:
        return 0
    return (end.year - start.year) * 12 + end.month - start.month


def count_business_days(start: date, end: date) -> int:
    """Count the business days between start and (inclusive) end."""
    if end < start:
        return 0
    return sum(1 for i in range((end - start).days + 1) if (start + timedelta(days=i)).isoweekday() < 6)


################################################################################
# Validation
################################################################################


def clean_report(fields: dict, data: dict) -> dict:
    """Validate and normalize report form data. Raises ValidationError."""
    errors = {}
    cleaned = {}
    for name in REPORT_INT_FIELDS:
        value = fields.get(name)
        if value in (None, ""):
            errors[name] = "Dieses Feld ist erforderlich."
            continue
        try:
            value = int(value)
            if value < 0 or value > 32767:
                raise ValueError
        except (TypeError, ValueError):
            errors[name] = "Bitte eine gültige, positive Zahl eingeben."
            continue
        cleaned[name] = value
    for name in ("datum_start", "datum_ende"):
        try:
            d = parse_date(fields.get(name))
        except ValueError:
            d = None
            errors[name] = "Bitte ein gültiges Datum eingeben."
        if d is None:
            errors.setdefault(name, "Dieses Feld ist erforderlich.")
        else:
            cleaned[name] = d.isoformat()
    if "datum_start" in cleaned and "datum_ende" in cleaned and cleaned["datum_ende"] < cleaned["datum_start"]:
        errors["datum_ende"] = "Das Enddatum darf nicht vor dem Startdatum liegen."
    dep = fields.get("department_id") or None
    if dep and not any(d["id"] == dep for d in data["departments"]):
        errors["department_id"] = "Die Abteilung existiert nicht."
    cleaned["department_id"] = dep
    for name in ("betrieb", "schule", "eingereicht_bei"):
        cleaned[name] = str(fields.get(name) or "").replace("\r\n", "\n")
    cleaned["eingereicht_bei"] = cleaned["eingereicht_bei"].strip()[:100]
    for name in ("fertig", "unterschrieben"):
        cleaned[name] = bool(fields.get(name))
    if errors:
        raise ValidationError(errors)
    return cleaned


def clean_profile(fields: dict) -> dict:
    errors = {}
    cleaned = {}
    for name in ("first_name", "last_name", "signature_place"):
        if name in fields:
            cleaned[name] = str(fields.get(name) or "").strip()[:150]
    if "start_date" in fields:
        try:
            d = parse_date(fields.get("start_date"))
            cleaned["start_date"] = d.isoformat() if d else None
        except ValueError:
            errors["start_date"] = "Bitte ein gültiges Datum eingeben."
    if "interval" in fields:
        if fields["interval"] not in INTERVALS:
            errors["interval"] = "Ungültiges Intervall."
        else:
            cleaned["interval"] = fields["interval"]
    if "pdf_mode" in fields:
        if fields["pdf_mode"] not in PDF_MODES:
            errors["pdf_mode"] = "Ungültiger PDF-Modus."
        else:
            cleaned["pdf_mode"] = fields["pdf_mode"]
    if "apply_signature" in fields:
        cleaned["apply_signature"] = bool(fields["apply_signature"])
    for name, (lo, hi) in SIGNATURE_LIMITS.items():
        if name in fields:
            try:
                value = float(fields[name])
                if not lo <= value <= hi:
                    raise ValueError
                cleaned[name] = int(value) if value.is_integer() else round(value, 1)
            except (TypeError, ValueError):
                errors[name] = f"Bitte einen Wert zwischen {lo} und {hi} eingeben."
    if errors:
        raise ValidationError(errors)
    return cleaned


def clean_department(fields: dict) -> dict:
    name = str(fields.get("name") or "").strip()
    if not name:
        raise ValidationError({"name": "Dieses Feld ist erforderlich."})
    return {"name": name[:200]}


################################################################################
# Current / missing reports
################################################################################


def active(records: list[dict]) -> list[dict]:
    return [r for r in records if not r.get("deleted_at")]


def period_for(d: date, interval: str) -> tuple[date, date] | None:
    """Return the report period (start, end) that contains the date `d`."""
    match interval:
        case "daily":
            return d, d
        case "weekly":
            return week_monday(d), week_friday(d)
        case "monthly":
            return d.replace(day=1), month_end(d)
    return None


def _report_range(r: dict) -> tuple[date, date] | None:
    try:
        start = parse_date(r.get("datum_start"))
        end = parse_date(r.get("datum_ende")) or start
    except ValueError:
        return None
    if start is None:
        return None
    return start, end


def _overlapping(reports: list[dict], start: date, end: date) -> list[dict]:
    result = []
    for r in reports:
        rng = _report_range(r)
        if rng and rng[0] <= end and rng[1] >= start:
            result.append(r)
    return result


def current_report(data: dict, today: date | None = None) -> dict | None:
    """Return the report for the current period, or None."""
    today = today or date.today()
    period = period_for(today, data["profile"].get("interval"))
    if not period:
        return None
    matches = _overlapping(active(data["reports"]), *period)
    if not matches:
        return None
    # Prefer a report that matches the period exactly:
    for r in matches:
        if _report_range(r) == period:
            return r
    return matches[0]


def missing_periods(data: dict, today: date | None = None) -> list[tuple[date, date]]:
    """
    Return the periods (start, end) since the start of the training for which
    no report exists, most recent first. The current period is excluded (it is
    handled as the 'current report').
    """
    profile = data["profile"]
    today = today or date.today()
    try:
        start = parse_date(profile.get("start_date"))
    except ValueError:
        start = None
    if not start or start >= today:
        return []
    reports = active(data["reports"])
    periods: list[tuple[date, date]] = []
    match profile.get("interval"):
        case "daily":
            d = start
            while d < today:
                if d.isoweekday() < 6:
                    periods.append((d, d))
                d += timedelta(days=1)
        case "weekly":
            current_monday = week_monday(today)
            if week_monday(start) < current_monday:
                # The first week may not start on a Monday:
                periods.append((start, max(start, week_friday(start))))
                d = week_monday(start) + timedelta(weeks=1)
                while d < current_monday:
                    periods.append((d, week_friday(d)))
                    d += timedelta(weeks=1)
        case "monthly":
            current_first = today.replace(day=1)
            if start.replace(day=1) < current_first:
                periods.append((start, month_end(start)))
                d = next_month(start.replace(day=1))
                while d < current_first:
                    periods.append((d, month_end(d)))
                    d = next_month(d)
        case _:
            return []
    missing = [p for p in periods if not _overlapping(reports, *p)]
    return sorted(missing, reverse=True)


def defaults_for_date(data: dict, d: date) -> dict:
    """Initial data for a report for the period containing the date `d`."""
    profile = data["profile"]
    interval = profile.get("interval")
    period = period_for(d, interval) or (week_monday(d), week_friday(d))
    start, end = period
    try:
        training_start = parse_date(profile.get("start_date"))
    except ValueError:
        training_start = None
    if training_start and start < training_start <= end:
        start = training_start  # first period of the training
    initial = {
        "jahr": start.year,
        "kalenderwoche": start.isocalendar()[1],
        "datum_start": start.isoformat(),
        "datum_ende": end.isoformat(),
    }
    if training_start:
        initial["ausbildungswoche"] = count_week_numbers(training_start, start)
        match interval:
            case "daily":
                initial["nummer"] = count_business_days(training_start, start)
            case "weekly":
                initial["nummer"] = initial["ausbildungswoche"]
            case "monthly":
                initial["nummer"] = count_months(training_start, start) + 1
    if "nummer" not in initial:
        initial["nummer"] = next_number(data)
    return initial


def next_number(data: dict) -> int:
    numbers = [int(r.get("nummer") or 0) for r in active(data["reports"])]
    return max(numbers, default=0) + 1


def new_report_defaults(data: dict, today: date | None = None) -> dict:
    """Initial data for the 'new report' form (like the old app's add view)."""
    today = today or date.today()
    initial = defaults_for_date(data, today)
    # Like in the old app, a new report continues the numbering:
    initial["nummer"] = next_number(data)
    initial.update(
        {
            "betrieb": "",
            "schule": "",
            "department_id": None,
            "fertig": False,
            "eingereicht_bei": "",
            "unterschrieben": False,
        }
    )
    return initial


def report_sort_key(r: dict):
    return (r.get("datum_start") or "", int(r.get("nummer") or 0))
