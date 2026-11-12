from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    telegram_token: SecretStr
    telegram_user_id: int
    healthcheck_url: str | None = None
    database_url: str = "sqlite:///data/bot.db"
