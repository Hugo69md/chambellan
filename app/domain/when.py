"""Hugo's date words ("vendredi 10h", "demain", "dans 2h") → a datetime or a day. Pure.

The LLM copies the words; this decides the date, because LLMs get weekdays wrong. Returns
None when unsure ("vendredi prochain", or "samedi" said on a Saturday): the caller then keeps
the LLM's reading.
"""

import re
from datetime import UTC, date, datetime, time, timedelta

from app.domain.parse_add import TIME, parse_day

MONTHS = {
    name: i
    for i, names in enumerate(
        [
            ("janvier", "janv", "january", "jan"),
            ("février", "fevrier", "févr", "fevr", "february", "feb"),
            ("mars", "march"),  # not "mar": that's mardi
            ("avril", "avr", "april", "apr"),
            ("mai", "may"),
            ("juin", "june", "jun"),
            ("juillet", "juil", "july", "jul"),
            ("août", "aout", "august", "aug"),
            ("septembre", "sept", "september", "sep"),
            ("octobre", "oct", "october"),
            ("novembre", "nov", "november"),
            ("décembre", "decembre", "déc", "dec", "december"),
        ],
        start=1,
    )
    for name in names
}
FILLER = {
    "le", "la", "l'", "à", "a", "au", "vers", "at", "around", "on", "the", "de", "du", "ce",
    "cet", "cette", "this", "et", "and", "avant", "before", "by", "d'ici", "pour", "matin",
    "morning", "h", "tous", "toutes", "les", "chaque", "every",
}  # fmt: skip
# "tous les mercredis": the next one. Full names only ("mars" is March, not "mar" + s).
PLURALS = {
    d + "s"
    for d in ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche",
              "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
}  # fmt: skip
# "de 14h à 15h30", "21h-5h30": the start is what we date; the end is the caller's business.
RANGE = re.compile(
    r"(\d{1,2}\s*h\s*\d{0,2}|\d{1,2}:\d{2})\s*(?:-|–|à|a|au|to)\s*\d{1,2}\s*(?:h\s*\d{0,2}|:\d{2})"
)
AT_WORDS = {"à", "a", "vers", "at", "around"}
LATER = {"soir", "tonight", "evening", "après-midi", "apres-midi", "aprem", "afternoon"}
AMBIGUOUS = {"prochain", "prochaine", "next", "suivant", "suivante"}
AMPM = re.compile(r"(\d{1,2})(?::(\d{2}))?(am|pm)")
NUM = re.compile(r"(\d{1,2})(?:er|st|nd|rd|th)?")
IN = re.compile(r"(\d{1,3})(min|h|j)?")
UNITS = {
    "min": 1, "mins": 1, "minute": 1, "minutes": 1,
    "h": 60, "heure": 60, "heures": 60, "hour": 60, "hours": 60,
    "j": 1440, "jour": 1440, "jours": 1440, "day": 1440, "days": 1440,
    "semaine": 10080, "semaines": 10080, "week": 10080, "weeks": 10080,
}  # fmt: skip


def _next_date(day: int, month: int, today: date) -> date | None:
    for year in (today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        if d >= today:
            return d
    return None


def _next_dom(day: int, today: date) -> date | None:
    """Next date with that day of the month ("le 31")."""
    y, m = today.year, today.month
    for _ in range(3):
        try:
            d = date(y, m, day)
            if d >= today:
                return d
        except ValueError:
            pass
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return None


def resolve_when(words: str, now: datetime) -> datetime | date | None:
    text = RANGE.sub(r"\1", words.lower().replace("’", "'"))
    toks = [t[:-1] if t in PLURALS else t for t in (t.strip(".,;!?()") for t in text.split())]
    today = now.date()
    day: date | None = None
    weekday = False  # the day came from a weekday name
    at: time | None = None
    later = False  # soir / après-midi: "8" means 20:00
    i = 0
    while i < len(toks):
        tok, prev = toks[i], toks[i - 1] if i else ""
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        i += 1
        if not tok or tok in FILLER:
            continue
        if tok in AMBIGUOUS:
            return None
        if tok in ("dans", "in"):
            m = IN.fullmatch(nxt)
            if not m:
                return None
            unit = m[2] or (toks[i + 1] if i + 1 < len(toks) else "")
            if unit not in UNITS:
                return None
            minutes = int(m[1]) * UNITS[unit]
            i += 1 if m[2] else 2
            if minutes < 1440:  # minutes/hours: an exact moment
                # Real elapsed time (via UTC): wall-clock adding is off by 1h across DST.
                later_utc = now.astimezone(UTC) + timedelta(minutes=minutes)
                return later_utc.astimezone(now.tzinfo).replace(second=0, microsecond=0)
            day, weekday = today + timedelta(minutes=minutes), False
        elif tok in LATER:
            later = True
            if tok in ("soir", "tonight") and day is None:
                day = today
        elif tok in ("midi", "noon"):
            at = time(12)
        elif tok in ("minuit", "midnight"):
            at = time(0)
        elif parsed := parse_day(tok, today):
            day, weekday = parsed
        elif m := TIME.fullmatch(tok):
            if int(m[1]) > 23 or int(m[2] or 0) > 59:
                return None
            at = time(int(m[1]), int(m[2] or 0))
        elif m := AMPM.fullmatch(tok):
            hour = int(m[1]) % 12 + (12 if m[3] == "pm" else 0)
            if int(m[1]) > 12 or int(m[2] or 0) > 59:
                return None
            at = time(hour, int(m[2] or 0))
        elif m := NUM.fullmatch(tok):
            n = int(m[1])
            if prev in AT_WORDS and n < 24 and nxt not in MONTHS:  # "à 9", "at 8"
                at = time(n)
                continue
            if nxt in MONTHS:  # "3 janvier", "1er mai"
                day, i = _next_date(n, MONTHS[nxt], today), i + 1
            elif prev == "le":  # "le 31"
                day = _next_dom(n, today)
            else:
                return None
            if day is None:
                return None
            weekday = False
        elif tok in MONTHS and (m := NUM.fullmatch(nxt)):  # "january 3"
            day, weekday, i = _next_date(int(m[1]), MONTHS[tok], today), False, i + 1
            if day is None:
                return None
        else:
            return None  # a word we don't know: let the LLM's reading stand

    if at is not None and later and at.hour < 12:
        at = at.replace(hour=at.hour + 12)
    if day is None and at is None:
        return None
    if at is None:
        if weekday and day == today:  # "samedi" on a Saturday: today or next week?
            return None
        return day
    if day is None:  # a time only: the next one
        dt = datetime.combine(today, at, now.tzinfo)
        return dt if dt > now else dt + timedelta(days=1)
    dt = datetime.combine(day, at, now.tzinfo)
    if weekday and dt <= now:  # "lundi 9h" said on Monday at 10:00: next Monday
        dt += timedelta(days=7)
    return dt
