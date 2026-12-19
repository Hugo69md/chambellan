from datetime import date, datetime

START = "Bellan, à vostre service. Que puis-je faire pour Vostre Magnificence ?"
HELP = (
    "📥 Écris-moi n'importe quoi, je le note dans l'inbox.\n\n"
    "/add [jour] [heure] [durée] titre : ajoute une tâche\n"
    "   ex. /add demain 18h 45m Courses\n"
    "   jour : auj, demain, lun…dim, 14/11 · durée : 30m par défaut\n"
    "   sans heure, la tâche va dans le backlog\n"
    "/today · /tomorrow : ton programme"
)
COMMANDS = {
    "add": "Ajouter une tâche",
    "today": "Programme du jour",
    "tomorrow": "Programme de demain",
    "help": "Aide",
}

CAPTURED = "📥 Noté dans l'inbox."
VOICE_SOON = "🎙️ Je ne comprends pas encore les vocaux. Écris-le-moi pour l'instant."
ADD_USAGE = "Il manque le titre. Ex. : /add demain 18h 45m Courses"

UNDO_BUTTON = "↩️ Annuler"
UNDONE = "↩️ Annulé."
ALREADY_UNDONE = "Déjà annulé."
UNDO_FAILED = "⚠️ Impossible de retirer l'événement du calendrier. Réessaie dans un moment."

CALENDAR_NOT_CONFIGURED = "📅 Le calendrier n'est pas encore configuré."
CALENDAR_ERROR = "⚠️ Calendrier injoignable. Réessaie dans un moment."
ALL_DAY = "Journée"
NO_TITLE = "(sans titre)"
NOTHING_PLANNED = "Rien de prévu."

BACKUP_CAPTION = "💾 Sauvegarde hebdo de la base de données."

WEEKDAYS = ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")
MONTHS = (
    "janv.", "févr.", "mars", "avr.", "mai", "juin",
    "juil.", "août", "sept.", "oct.", "nov.", "déc.",
)  # fmt: skip


def day_label(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"


def added_planned(title: str, start: datetime, end: datetime) -> str:
    return f"📅 {title}\n{day_label(start.date())} {start:%H:%M}–{end:%H:%M}"


def added_backlog(title: str) -> str:
    return f"📋 Backlog : {title}\n(pas d'heure, donc pas dans le calendrier)"


def added_no_calendar(title: str) -> str:
    return f"📋 Sauvé : {title}\n⚠️ Pas ajouté au calendrier (indisponible)."


def agenda(tomorrow: bool, day: date, lines: list[str]) -> str:
    label = "Demain" if tomorrow else "Aujourd'hui"
    return f"📅 {label} · {day_label(day)}\n" + ("\n".join(lines) or NOTHING_PLANNED)
