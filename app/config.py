from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    PAGE_ACCESS_TOKEN: str = ""
    META_APP_SECRET: str = ""
    VERIFY_TOKEN: str = "gym_verify_secret_123"
    META_GRAPH_VERSION: str = "v27.0"
    PAGE_INBOX_APP_ID: str = "263902037430900"

    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"

    DB_PATH: str = "/data/bot.db"
    KB_CSV_URL: str = ""
    KB_JSON_PATH: str = str(BASE_DIR / "data" / "gym_kb.json")

    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHAT_ID: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )
