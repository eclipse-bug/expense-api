from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings, read from environment variables or a local .env file.

    API_KEY has no default: constructing Settings without it raises a
    ValidationError, so the application refuses to start.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    api_key: SecretStr = Field(min_length=1)
    database_url: str = "sqlite:///./data/expenses.db"
