"""Configuration shared by the application and offline billing tools."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class BillingSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    billing_ledger_path: Path = Path("./billing-data/ledger.sqlite3")
