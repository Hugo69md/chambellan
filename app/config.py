from zoneinfo import ZoneInfo

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

TZ = ZoneInfo("Europe/Paris")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    telegram_token: SecretStr
    telegram_user_id: int
    healthcheck_url: str | None = None
    database_url: str = "sqlite:///data/bot.db"

    # Google Calendar. Without these the bot still runs; calendar features say "not configured".
    google_service_account_b64: SecretStr | None = None  # base64 of the service-account JSON key
    gcal_planning_id: str | None = None  # 🤖 Planning: the bot writes here
    gcal_fixe_id: str | None = None  # 📌 Fixe: read-only for now
    gcal_primary_id: str | None = None  # Hugo's own calendar: read-only, always locked
