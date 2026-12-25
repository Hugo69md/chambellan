from datetime import date, datetime

from app.config import TZ
from app.domain.models import ListItem, Task, TaskStatus
from app.planner.plan import Routine

START = "Bellan, à vostre service. Que puis-je faire pour Vostre Magnificence ?"
HELP = (
    "📥 Écris-moi ou envoie un vocal (français, anglais, mélangé) : tâches, rdv, courses, "
    "questions.\n"
    "   ex. « acheter du savon, appeler la banque demain, dentiste vendredi 10h »\n"
    "↩️ Annuler défait tout le message. Pour corriger, réponds à mon message.\n\n"
    "/add [jour] [heure] [durée] titre : sans IA\n"
    "   ex. /add demain 18h 45m Courses (sans heure : backlog)\n"
    "/today · /tomorrow : ton programme (✅ / ❌ sous chaque tâche)\n"
    "/routine : tes horaires (trajet, sommeil…), à changer en me l'écrivant\n"
    "/inbox · /backlog : tes tâches\n"
    "/lists · /list courses : tes listes\n"
    "/undo : annule la dernière action\n"
    "/setup : connecter ton Google Agenda\n"
    "/probleme : en réponse à un message qui a raté, pour me le signaler"
)
COMMANDS = {
    "add": "Ajouter une tâche (sans IA)",
    "today": "Programme du jour",
    "tomorrow": "Programme de demain",
    "routine": "Ma routine",
    "inbox": "Inbox",
    "backlog": "Backlog",
    "lists": "Listes",
    "undo": "Annuler la dernière action",
    "setup": "Connecter Google Agenda",
    "probleme": "Signaler un problème (en réponse au message)",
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

CALENDAR_NOT_CONFIGURED = "📅 Aucun agenda connecté. Tape /setup pour le connecter."
CALENDAR_ERROR = "⚠️ Calendrier injoignable. Réessaie dans un moment."
NOT_IN_CALENDAR = "\n   ⚠️ Pas dans le calendrier (indisponible)."
ALL_DAY = "Journée"
NO_TITLE = "(sans titre)"
NOTHING_PLANNED = "Rien de prévu."
NOTHING_HERE = "Rien ici."
NO_LISTS = "Aucune liste. Ex. : « ajoute du lait aux courses »."
CLEAR_CHECKED = "🧹 Retirer les cochés"

BACKUP_CAPTION = "💾 Sauvegarde hebdo de la base de données."

# --- welcome + Google Calendar setup (app/bot/setup.py) ---
SETUP_OFFER = (
    "📅 Pour que je mette tes tâches et tes rdv dans ton agenda, connecte ton Google Agenda "
    "(5 min). Sans agenda, tout le reste marche déjà."
)
SETUP_BUTTON = "📅 Connecter mon agenda"
SETUP_LATER_BUTTON = "Plus tard"
SETUP_LATER = "OK. Tape /setup quand tu veux."
SETUP_FIXE = "✅ 🤖 Planning connecté.\n\n👉 Maintenant, envoie-moi l'ID de 📌 Fixe."
SETUP_DONE = (
    "✅ Agenda connecté ! Tes tâches vont dans 🤖 Planning, tes rdv dans 📌 Fixe.\n\n"
    "Pour les voir sur ton téléphone :\n"
    "• Android : appli Google Agenda → ☰ → coche 🤖 Planning et 📌 Fixe.\n"
    "• iPhone : Réglages → Apps → Calendrier → Comptes → ajoute ton compte Google. "
    "S'ils n'apparaissent pas : calendar.google.com/calendar/syncselect et coche-les.\n\n"
    "Essaie : « dentiste vendredi 10h »."
)


def setup_steps(email: str) -> str:
    """HTML: the address is in <code> so one tap copies it."""
    return (
        "📅 <b>Connecter ton Google Agenda</b> (plus simple sur ordinateur)\n\n"
        "1. Ouvre calendar.google.com\n"
        "2. À gauche, « Autres agendas » → ＋ → « Créer un agenda ». "
        "Nomme-le « 🤖 Planning ». Refais pareil pour « 📌 Fixe ».\n"
        "3. Pour chacun des deux : ⋮ → « Paramètres et partage » → « Partager avec des "
        "personnes ou des groupes spécifiques » → ajoute cette adresse :\n"
        f"<code>{email}</code>\n"
        "avec l'autorisation « <b>Apporter des modifications aux événements</b> » "
        "(pas « Afficher… »).\n"
        "4. Sur la même page, section « Intégrer l'agenda » : copie l'« ID de l'agenda » "
        "(il finit par @group.calendar.google.com).\n\n"
        "👉 Envoie-moi l'ID de 🤖 Planning."
    )


def setup_no_access(email: str) -> str:
    return (
        "❌ Je n'arrive pas à écrire dans cet agenda. Vérifie l'ID, et qu'il est partagé avec\n"
        f"<code>{email}</code>\n"
        "en « Apporter des modifications aux événements ». Puis renvoie-moi l'ID."
    )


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


CORRECTION_MARK = "\n\nCorrection : "
STRONG_NOTE = "🧠 Deux corrections : j'ai demandé à un modèle plus puissant.\n"


def correction(original: str, fix: str) -> str:
    return f"{original}{CORRECTION_MARK}{fix}"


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


def fixed_line(title: str, start: datetime, end: datetime, weekly: bool = False) -> str:
    return f"📌 {title} · {span(start, end)}{' · chaque semaine' if weekly else ''}"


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


# --- planner (Phase 3) ---
NO_ROOM = "\n   ⏳ Pas de place cette semaine, je le garde au chaud."
DROP_BUTTON = "🗑️ Abandonner"
REPLAN_BUTTON = "🔁 Replanifier"
VALIDATE_BUTTON = "✅ Valider"
NOTHING_CHANGED = "↩️ Rien n'a changé."
BLOCK_TITLE = "⛔ Indisponible"
ROUTINE_INVALID = (
    "⚠️ Je n'ai pas pu enregistrer ça (valeur hors limites). Ex. : « 40 min de trajet »."
)
REASONS = ("⏱️ Pas le temps", "📍 Pas au bon endroit", "🪫 Pas d'énergie", "🐘 Trop gros")
REASON_KEYS = ("time", "place", "energy", "too_big")


def deleted_question(title: str) -> str:
    return f"🗑️ Tu as retiré « {title} » de l'agenda. Je l'abandonne ou je le replace ?"


def replaced_line(t: Task) -> str:
    if t.start and t.end:
        return f"🔁 Replacé : {t.title} · {span(t.start, t.end)}"
    return f"⏳ {t.title} : pas de place cette semaine, je le garde au chaud."


def routine_line(r: Routine) -> str:
    return (
        f"⚙️ Routine : trajet {r.commute_min} min · {r.sleep_hours:g} h de sommeil après un "
        f"shift · nuits {r.sleep_from:%H:%M}–{r.sleep_to:%H:%M} · {r.max_tasks} tâches/jour max"
    )


def routine_text(r: Routine, shifts: list[tuple[datetime, datetime]] = []) -> str:  # noqa: B006
    week = "\n".join(f"• {span(a, b)}" for a, b in shifts) or "aucun dans les 7 jours"
    return (
        f"{routine_line(r)}\n\n"
        f"🏭 Shifts (7 jours) :\n{week}\n\n"
        "Pour changer, écris-le-moi, ex. :\n"
        "« 40 min de trajet, je dors 9h après le taf, sinon de 1h à 9h, max 4 tâches par jour »\n"
        "Tes shifts : « je bosse lundi et mardi de 21h à 5h30 toutes les semaines »"
    )


def _moved(t: Task, before: datetime | None, after: datetime | None) -> str:
    was = f"{before.astimezone(TZ):%H:%M}" if before else "?"
    return f"↪️ {t.title} : {was} → {at(after) if after else 'plus tard'}"


def change_preview(
    start: datetime,
    end: datetime,
    moved: list[tuple[Task, datetime | None, datetime | None]],
    kept: list[tuple[str, datetime]],
) -> str:
    lines = [f"🔄 Indisponible {span(start, end)}"]
    lines += [_moved(t, a, b) for t, a, b in moved] or ["Rien à déplacer."]
    lines += [f"⚠️ {title} à {when.astimezone(TZ):%H:%M} reste prévu." for title, when in kept]
    return "\n".join(lines)


def change_done(start: datetime, end: datetime, moved: list[Task]) -> str:
    lines = [f"✅ C'est noté : indisponible {span(start, end)}"]
    lines += [replaced_line(t) for t in moved]
    return "\n".join(lines)


def low_credit(balance: float) -> str:
    return (
        f"💳 Crédit OpenRouter bas : {balance:.2f} $ restants.\n"
        "Il ne sert que quand Groq et les modèles gratuits sont épuisés. "
        "Recharger : openrouter.ai/settings/credits"
    )


def cancelled_line(title: str, gone: list[tuple[str, datetime | None, bool]]) -> str:
    if not gone:
        return f"❓ Je ne trouve pas « {title} » dans 📌 Fixe (seulement ce que j'y ai mis)."
    shown = [
        f"{t}{' · ' + at(start) if start else ''}{' · chaque semaine' if series else ''}"
        for t, start, series in gone[:3]
    ]
    more = f" (+{len(gone) - 3})" if len(gone) > 3 else ""
    return "🗑️ Retiré de 📌 Fixe : " + ", ".join(shown) + more


# --- /probleme ---
PROBLEM_HOW = (
    "↩️ Réponds au message qui pose problème (glisse-le vers la gauche) avec /probleme et "
    "ce qui ne va pas.\nEx. : /probleme il a mis le rdv lundi au lieu de mardi"
)
PROBLEM_SENT = "📨 Merci, c'est signalé à Hugo (avec le message concerné)."
PROBLEM_FAILED = "⚠️ Je n'ai pas pu envoyer le signalement. Réessaie dans un moment."


def ticket_subject(who: str, description: str) -> str:
    return f"[Bellan] Problème signalé par {who} : {description[:60] or 'sans description'}"


def ticket_body(
    who: str,
    when: datetime,
    description: str,
    quoted: str,
    original: str | None,
    actions: list[dict[str, object]],
    undone: bool | None,
    providers: str,
) -> str:
    lines = [
        f"Signalé par : {who}",
        f"Quand : {when.astimezone(TZ):%Y-%m-%d %H:%M} (Paris)",
        "",
        "Description :",
        description or "(aucune)",
        "",
        "Message concerné :",
        quoted or "(sans texte : vocal, photo…)",
    ]
    if original is not None:
        lines += [
            "",
            "Ce que la personne avait écrit :",
            original,
            "",
            "Actions comprises par l'IA :",
        ]
        lines += [f"- {a}" for a in actions] or ["- (aucune)"]
        lines.append(f"Annulé depuis : {'oui' if undone else 'non'}")
    lines += ["", f"IA : {providers}"]
    return "\n".join(lines)
