from datetime import date, datetime

from app.config import TZ
from app.domain.models import ListItem, Task, TaskStatus

START = "Bellan, à vostre service. Que puis-je faire pour Vostre Magnificence ?"
HELP = (
    "📥 Écris-moi ou envoie un vocal (français, anglais, mélangé) : tâches, rdv, courses, "
    "questions.\n"
    "   ex. « acheter du savon, appeler la banque demain, dentiste vendredi 10h »\n"
    "↩️ Annuler défait tout le message. Pour corriger, réponds à mon message.\n\n"
    "/add [jour] [heure] [durée] titre : sans IA\n"
    "   ex. /add demain 18h 45m Courses (sans heure : backlog)\n"
    "/today · /tomorrow : ton programme\n"
    "/inbox · /backlog : tes tâches\n"
    "/lists · /list courses : tes listes\n"
    "/undo : annule la dernière action"
)
COMMANDS = {
    "add": "Ajouter une tâche (sans IA)",
    "today": "Programme du jour",
    "tomorrow": "Programme de demain",
    "inbox": "Inbox",
    "backlog": "Backlog",
    "lists": "Listes",
    "undo": "Annuler la dernière action",
    "help": "Aide",
}

ADD_USAGE = "Il manque le titre. Ex. : /add demain 18h 45m Courses"
AI_DOWN = "🤖 IA indisponible, c'est sauvegardé dans l'inbox."
NOT_UNDERSTOOD = "📥 Pas compris, gardé dans l'inbox pour le tri."
VOICE_LATER = "🎙️ Je l'écouterai plus tard. Si c'est urgent, écris-le."
VOICE_EMPTY = "🎙️ Je n'ai rien entendu."

UNDO_BUTTON = "↩️ Annuler"
EDIT_BUTTON = "✏️ Modifier"
EDIT_HOW = (
    "Réponds à mon message (glisse-le vers la gauche) avec la correction, ex. « non, samedi 10h »."
)
UNDONE = "↩️ Annulé."
CORRECTED = "✏️ Corrigé ↓"
ALREADY_UNDONE = "Déjà annulé."
NOTHING_TO_UNDO = "Rien à annuler."
UNDO_FAILED = "⚠️ Impossible d'annuler (calendrier injoignable). Réessaie dans un moment."
EXPIRED = "Plus d'actualité."
TASK_NOT_FOUND = "❓ Je ne trouve pas cette tâche."

CALENDAR_NOT_CONFIGURED = "📅 Le calendrier n'est pas encore configuré."
CALENDAR_ERROR = "⚠️ Calendrier injoignable. Réessaie dans un moment."
NOT_IN_CALENDAR = "\n   ⚠️ Pas dans le calendrier (indisponible)."
ALL_DAY = "Journée"
NO_TITLE = "(sans titre)"
NOTHING_PLANNED = "Rien de prévu."
NOTHING_HERE = "Rien ici."
NO_LISTS = "Aucune liste. Ex. : « ajoute du lait aux courses »."
CLEAR_CHECKED = "🧹 Retirer les cochés"

BACKUP_CAPTION = "💾 Sauvegarde hebdo de la base de données."

WEEKDAYS = ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")
MONTHS = (
    "janv.", "févr.", "mars", "avr.", "mai", "juin",
    "juil.", "août", "sept.", "oct.", "nov.", "déc.",
)  # fmt: skip


def day_label(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"


def at(dt: datetime) -> str:
    local = dt.astimezone(TZ)
    return f"{day_label(local.date())} {local:%H:%M}"


def span(start: datetime, end: datetime) -> str:
    return f"{at(start)}–{end.astimezone(TZ):%H:%M}"


def heard(text: str) -> str:
    return f"🎙️ « {text[:300]}{'…' if len(text) > 300 else ''} »\n"


def question(q: str) -> str:
    return f"❓ {q}"


def answered(original: str, q: str, choice: str) -> str:
    return f"{original}\n\n(Ta question : {q} Ma réponse : {choice})"


def correction(original: str, fix: str) -> str:
    return f"{original}\n\nCorrection : {fix}"


def undone(text: str) -> str:
    return f"↩️ Annulé : « {text[:80]} »"


def task_desc(t: Task) -> str:
    if t.start and t.end:
        return f"{t.title} · {span(t.start, t.end)}"
    out = t.title
    if t.day:
        out += f" · {day_label(t.day)}"
    if t.deadline:
        out += f" · avant le {day_label(t.deadline)}"
    return out


def task_line(t: Task, calendar_ok: bool = True, updated: bool = False) -> str:
    if updated:
        icon = "✏️"
    elif t.status == TaskStatus.someday:
        icon = "💡 Un jour :"
    else:
        icon = "📅" if t.start else "📋"
    return f"{icon} {task_desc(t)}{'' if calendar_ok else NOT_IN_CALENDAR}"


def done_line(title: str) -> str:
    return f"✅ Fait : {title}"


def dropped_line(title: str) -> str:
    return f"🗑️ Supprimé : {title}"


def fixed_line(title: str, start: datetime, end: datetime) -> str:
    return f"📌 {title} · {span(start, end)}"


def items_line(name: str, items: list[str]) -> str:
    return f"🛒 {name} : {', '.join(items)}"


def removed_line(name: str, items: list[str], whole: bool) -> str:
    if not items:
        return f"❓ Rien à retirer de {name}."
    what = "Liste supprimée" if whole else "Retiré"
    return f"🗑️ {what} · {name} : {', '.join(items)}"


def which_date(title: str, a: str, b: str) -> str:
    return f"❓ {title} : {a} ou {b} ?"


def task_list(kind: str, tasks: list[Task]) -> str:
    head = "📥 Inbox" if kind == "inbox" else "📋 Backlog"
    return f"{head}\n" + ("\n".join(f"• {task_desc(t)}" for t in tasks) or NOTHING_HERE)


def list_title(name: str, items: list[ListItem]) -> str:
    return f"🛒 {name}" if items else f"🛒 {name} : vide."


def lists_overview(rows: list[tuple[str, int]]) -> str:
    return "\n".join(f"🛒 {name} ({n})" for name, n in rows) or NO_LISTS


def agenda(today: date, day: date, lines: list[str], todo: list[Task]) -> str:
    offset = (day - today).days
    label = {0: "Aujourd'hui", 1: "Demain"}.get(offset, day_label(day).capitalize())
    text = f"📅 {label} · {day_label(day)}\n" + ("\n".join(lines) or NOTHING_PLANNED)
    if todo:
        text += "\n\nÀ caser :\n" + "\n".join(f"• {t.title}" for t in todo)
    return text
