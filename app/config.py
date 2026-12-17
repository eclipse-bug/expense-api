from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_API_KEYS = frozenset({"change-me"})


class Settings(BaseSettings):
    """Application settings, read from environment variables or a local .env file.

    API_KEY has no default: constructing Settings without it raises a
    ValidationError, so the application refuses to start.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    api_key: SecretStr = Field(min_length=1)
    database_url: str = "sqlite:///./data/expenses.db"

    @field_validator("api_key")
    @classmethod
    def _not_the_placeholder(cls, value: SecretStr) -> SecretStr:
        # .env.example is public; starting with its value would mean a known key.
        if value.get_secret_value() in PLACEHOLDER_API_KEYS:
            raise ValueError("is still the placeholder from .env.example; set a real secret")
        return value
