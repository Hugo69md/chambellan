import asyncio
import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar
from uuid import uuid4

import structlog
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from app.gcal.mapping import fixed_event, is_ours

log = structlog.get_logger()

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
T = TypeVar("T")


class GCal:
    """Async wrapper around the (sync) Google client. Writes only ever target 🤖 Planning."""

    def __init__(
        self, service: Any, planning_id: str, read_ids: list[str], fixe_id: str | None = None
    ) -> None:
        self._svc = service
        self.planning_id = planning_id
        self.fixe_id = fixe_id  # 📌 Fixe: fixed events the bot creates on request
        self.read_ids = read_ids
        # One lock per GCal, and one GCal (own service) per user: httplib2 isn't thread-safe.
        self._lock = asyncio.Lock()

    async def _run(self, fn: Callable[[], T]) -> T:
        async with self._lock:
            return await asyncio.to_thread(fn)

    async def insert(self, body: dict[str, Any], calendar: str | None = None) -> None:
        """Idempotent: the event id is ours, so a retry of a done insert gets 409."""
        cal = calendar or self.planning_id

        def call() -> None:
            try:
                self._svc.events().insert(calendarId=cal, body=body).execute()
            except HttpError as e:
                if e.resp.status != 409:
                    raise

        await self._run(call)

    async def upsert(self, body: dict[str, Any]) -> None:
        """Create or update one of our 🤖 Planning events (insert, 409 means it exists: patch)."""

        def call() -> None:
            events = self._svc.events()
            try:
                events.insert(calendarId=self.planning_id, body=body).execute()
            except HttpError as e:
                if e.resp.status != 409:
                    raise
                existing = events.get(calendarId=self.planning_id, eventId=body["id"]).execute()
                if not is_ours(existing):
                    raise PermissionError(f"refusing to change unmanaged event {body['id']}") from e
                patch = {k: v for k, v in body.items() if k != "id"}
                events.patch(calendarId=self.planning_id, eventId=body["id"], body=patch).execute()

        await self._run(call)

    async def delete_ours(self, event_id: str, calendar: str | None = None) -> None:
        """Delete one of our events, refusing any event the assistant doesn't manage."""
        cal = calendar or self.planning_id

        def call() -> None:
            events = self._svc.events()
            try:
                event = events.get(calendarId=cal, eventId=event_id).execute()
            except HttpError as e:
                if e.resp.status in (404, 410):  # already gone: double tap
                    return
                raise
            if event.get("status") == "cancelled":
                return
            if not is_ours(event):
                raise PermissionError(f"refusing to delete unmanaged event {event_id}")
            events.delete(calendarId=cal, eventId=event_id).execute()

        await self._run(call)

    async def get(self, event_id: str, calendar: str | None = None) -> dict[str, Any] | None:
        """One event (🤖 Planning by default), None if it's gone (deleted, cancelled)."""
        cal = calendar or self.planning_id

        def call() -> dict[str, Any] | None:
            try:
                ev: dict[str, Any] = (
                    self._svc.events().get(calendarId=cal, eventId=event_id).execute()
                )
            except HttpError as e:
                if e.resp.status in (404, 410):
                    return None
                raise
            return None if ev.get("status") == "cancelled" else ev

        return await self._run(call)

    async def events_between(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        def call() -> list[dict[str, Any]]:
            items: list[dict[str, Any]] = []
            for cal in self.read_ids:
                resp = (
                    self._svc.events()
                    .list(
                        calendarId=cal,
                        timeMin=start.isoformat(),
                        timeMax=end.isoformat(),
                        singleEvents=True,
                        orderBy="startTime",
                    )
                    .execute()
                )
                items += resp.get("items", [])
            return items

        return await self._run(call)


def _key_info(key_b64: str) -> dict[str, Any]:
    return json.loads(base64.b64decode(key_b64))  # type: ignore[no-any-return]


def service_email(key_b64: str) -> str:
    """The address users share their calendars with."""
    return str(_key_info(key_b64)["client_email"])


def make_gcal(
    key_b64: str, planning: str | None, fixe: str | None = None, primary: str | None = None
) -> GCal | None:
    if not (key_b64 and planning):
        return None
    creds = service_account.Credentials.from_service_account_info(_key_info(key_b64), scopes=SCOPES)  # type: ignore[no-untyped-call]
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    read_ids = [c for c in (planning, fixe, primary) if c]
    return GCal(service, planning, read_ids, fixe)


async def can_write(key_b64: str, calendar_id: str) -> bool:
    """Shared with us *with edit rights*? (Google's default share is read-only.)

    Writes and deletes a 1-minute test event: reading alone doesn't prove it.
    """
    try:
        g = make_gcal(key_b64, calendar_id)
        if g is None:
            return False
        start = datetime.now(UTC)
        eid = uuid4().hex
        await g.insert(fixed_event(eid, "test", start, start + timedelta(minutes=1)))
        await g.delete_ours(eid)
        return True
    except Exception as e:  # 404 not shared / 403 read-only / bad id
        log.info(
            "calendar_check_failed", error=type(e).__name__, status=getattr(e, "status_code", None)
        )
        return False
