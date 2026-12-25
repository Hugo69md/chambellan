"""`/add [jour] [heure] [durée] titre`, no LLM. Pure: `now` is passed in."""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

RELATIVE = {
    "auj": 0, "aujourd'hui": 0, "today": 0,
    "dem": 1, "demain": 1, "tomorrow": 1,
    "après-demain": 2, "apres-demain": 2,
}  # fmt: skip
WEEKDAYS = {
    name: i
    for i, names in enumerate(
        [
            ("lun", "lundi", "mon", "monday"),
            ("mar", "mardi", "tue", "tuesday"),
            ("mer", "mercredi", "wed", "wednesday"),
            ("jeu", "jeudi", "thu", "thursday"),
            ("ven", "vendredi", "fri", "friday"),
            ("sam", "samedi", "sat", "saturday"),
            ("dim", "dimanche", "sun", "sunday"),
        ]
    )
    for name in names
}
DATE = re.compile(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}))?")
TIME = re.compile(r"(\d{1,2})(?:h|:)(\d{2})?")
DURATION = re.compile(r"(\d{1,2})h(\d{2})?|(\d{1,3})m(?:in)?")
DEFAULT_DURATION_MIN = 30


@dataclass(frozen=True)
class ParsedAdd:
    title: str
    start: datetime | None  # None: no time given, goes to the backlog
    duration_min: int


def parse_day(token: str, today: date) -> tuple[date, bool] | None:
    """(date, is_weekday) for a day token, None if it isn't one."""
    tok = token.lower().replace("’", "'").rstrip(".")
    if tok in RELATIVE:
        return today + timedelta(days=RELATIVE[tok]), False
    if tok in WEEKDAYS:
        return today + timedelta(days=(WEEKDAYS[tok] - today.weekday()) % 7), True
    if m := DATE.fullmatch(tok):
        try:
            d = date(int(m[3] or today.year), int(m[2]), int(m[1]))
            if m[3] is None and d < today:
                d = d.replace(year=d.year + 1)
        except ValueError:
            return None
        return d, False
    return None


def parse_add(text: str, now: datetime) -> ParsedAdd:
    tokens = text.split()
    if not tokens:
        return ParsedAdd("", None, 0)
    i = 0
    day = parse_day(tokens[0], now.date())
    if day:
        i = 1

    m = TIME.fullmatch(tokens[i]) if i < len(tokens) else None
    if not m or int(m[1]) > 23 or int(m[2] or 0) > 59:
        # No time: keep the whole text (day word included) so nothing is lost.
        return ParsedAdd(text.strip(), None, 0)
    i += 1
    at = time(int(m[1]), int(m[2] or 0))
    d = day[0] if day else now.date()
    start = datetime.combine(d, at, now.tzinfo)
    if start <= now and (day is None or day[1]):  # "9h" or "lun 9h" already past: next one
        start = datetime.combine(d + timedelta(days=7 if day else 1), at, now.tzinfo)

    duration = DEFAULT_DURATION_MIN
    if i < len(tokens) and (dm := DURATION.fullmatch(tokens[i].lower())):
        minutes = int(dm[1]) * 60 + int(dm[2] or 0) if dm[1] else int(dm[3])
        if minutes > 0:
            duration, i = minutes, i + 1

    return ParsedAdd(" ".join(tokens[i:]), start, duration)
