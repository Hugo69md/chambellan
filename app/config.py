from zoneinfo import ZoneInfo

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

TZ = ZoneInfo("Europe/Paris")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_ignore_empty=True)

    telegram_token: SecretStr
    telegram_user_id: int  # Hugo, the admin
    # Friends, e.g. [123,456]. Each gets their own DB and calendars (app/bot/accounts.py).
    telegram_guest_ids: list[int] = []
    healthcheck_url: str | None = None
    database_url: str = "sqlite:///data/bot.db"

    # Google Calendar. Without these the bot still runs; calendar features say "not configured".
    google_service_account_b64: SecretStr | None = None  # base64 of the service-account JSON key
    gcal_planning_id: str | None = None  # 🤖 Planning: the bot writes here
    gcal_fixe_id: str | None = None  # 📌 Fixe: read-only for now
    # Hugo's calendars. Guests connect theirs with /setup (stored in their own DB).
    gcal_primary_id: str | None = None  # Hugo's own calendar: read-only, always locked

    # LLM + speech-to-text (Phase 2). Groq first, OpenRouter's free models as fallback.
    # Without any key the bot runs in degraded mode: everything goes to the inbox.
    groq_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    # Free models rotate: refresh from openrouter.ai/models?supported_parameters=tools
    # At most 3 (OpenRouter's limit). 2026-12-25: nemotron-3-ultra's provider returned 404,
    # gemma/glm are often rate-limited; nemotron-3.5-super-vl answered.
    openrouter_models: list[str] = [
        "nvidia/nemotron-3.5-super-vl:free",
        "google/gemma-4-31b-it:free",
        "z-ai/glm-5.3:free",
    ]
    # Last resort, paid from Hugo's OpenRouter credit (~0.02 cent/message). Empty: off.
    openrouter_paid_model: str | None = "openai/gpt-oss-120b"
    openrouter_low_balance_usd: float = 1.0  # Hugo gets a Telegram message below this
    # From the 2nd correction of the same message ("non, c'est…" twice): a stronger model.
    # ~0.6 cent per use. Empty: off.
    strong_model: str | None = "anthropic/claude-sonnet-5.5"

    # /probleme tickets by mail (Gmail: an app password). Without it: to Hugo on Telegram.
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    ticket_to: str | None = None  # default: smtp_user
