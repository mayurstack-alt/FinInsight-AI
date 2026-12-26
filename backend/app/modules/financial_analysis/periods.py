"""Annual reporting dates shared by calculations and historical risk rules."""

import re
from datetime import date, datetime

_YEAR = re.compile(r"(?:FY\s*)?(20\d{2})(?:\s*[-/]\s*((?:20)?\d{2}))?", re.IGNORECASE)
_MONTH = r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
_DATE = re.compile(
    rf"\b(?:\d{{1,2}}\s+(?:{_MONTH})|(?:{_MONTH})\s+\d{{1,2}}),?\s+20\d{{2}}\b",
    re.IGNORECASE,
)


def fiscal_year(period: str) -> int | None:
    match = _YEAR.fullmatch(period.strip())
    if match is None:
        return None
    first, last = match.groups()
    if last is None:
        return int(first)
    end_year = int(last) if len(last) == 4 else 2000 + int(last)
    return end_year if end_year == int(first) + 1 else None


def closing_date(label: str | None) -> date | None:
    if not label:
        return None
    match = _DATE.search(
        re.sub(
            r"(\d)(?:st|nd|rd|th)\b",
            r"\1",
            " ".join(label.split()),
            flags=re.IGNORECASE,
        )
    )
    if match is None:
        return None
    parts = match.group().replace(",", "").split()
    if not parts[0].isdigit():
        parts[0], parts[1] = parts[1], parts[0]
    parts[1] = parts[1][:3]
    try:
        return datetime.strptime(" ".join(parts), "%d %b %Y").date()
    except ValueError:
        return None


def ordered_years(periods: list[str]) -> list[str]:
    by_year: dict[int, str] = {}
    for period in periods:
        year = fiscal_year(period)
        if year is not None and (year not in by_year or period < by_year[year]):
            by_year[year] = period
    return [by_year[year] for year in sorted(by_year, reverse=True)]


def consecutive(current: str, prior: str) -> bool:
    first, second = fiscal_year(current), fiscal_year(prior)
    return first is not None and second is not None and first - second == 1
