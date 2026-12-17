import os

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_API_KEYS = frozenset({"change-me"})


def default_database_url() -> str:
    """Local default: a file under ./data. On Vercel (which sets VERCEL=1) the code
    directory is read-only and only /tmp is writable, so the default moves there.
    /tmp on Vercel is per instance and temporary: set DATABASE_URL for real persistence."""
    if os.environ.get("VERCEL"):
        return "sqlite:////tmp/expenses.db"
    return "sqlite:///./data/expenses.db"


class Settings(BaseSettings):
    """Application settings, read from environment variables or a local .env file.

    API_KEY has no default: constructing Settings without it raises a
    ValidationError, so the application refuses to start.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    api_key: SecretStr = Field(min_length=1)
    database_url: str = Field(default_factory=default_database_url)

    @field_validator("api_key")
    @classmethod
    def _not_the_placeholder(cls, value: SecretStr) -> SecretStr:
        # .env.example is public; starting with its value would mean a known key.
        if value.get_secret_value() in PLACEHOLDER_API_KEYS:
            raise ValueError("is still the placeholder from .env.example; set a real secret")
        return value
