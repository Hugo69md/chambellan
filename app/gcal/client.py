import asyncio
import base64
import json
from collections.abc import Callable
from datetime import datetime
from typing import Any, TypeVar

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from app.config import Settings
from app.gcal.mapping import is_ours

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
        # ponytail: one lock serialises every call (httplib2 isn't thread-safe). Fine for one user.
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


def gcal_from_settings(s: Settings) -> GCal | None:
    key = s.google_service_account_b64.get_secret_value() if s.google_service_account_b64 else ""
    if not (key and s.gcal_planning_id):
        return None
    info = json.loads(base64.b64decode(key))
    creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)  # type: ignore[no-untyped-call]
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    read_ids = [c for c in (s.gcal_planning_id, s.gcal_fixe_id, s.gcal_primary_id) if c]
    return GCal(service, s.gcal_planning_id, read_ids, s.gcal_fixe_id)
