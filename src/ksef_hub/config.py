"""Application settings from environment variables (prefix ``KSEFHUB_``) and a local ``.env``."""

import base64
import binascii
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ksef_hub.demo.companies import DEMO_COMPANY
from ksef_hub.ksef.client import TEST_BASE_URL, ensure_test_environment


def _pem(value: str) -> bytes:
    """PEM given as text (with real or ``\\n`` newlines) or as Base64 of the PEM file."""
    text = value.strip().replace("\\n", "\n")
    if text.startswith("-----BEGIN"):
        return text.encode()
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("expected a PEM block or Base64 of a PEM file") from exc


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KSEFHUB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # compose passes unset variables as ""
    )

    environment: Literal["local", "production", "test"] = "local"
    database_url: str = "postgresql+asyncpg://ksefhub:ksefhub@localhost:5434/ksefhub"
    redis_url: str = "redis://localhost:6381/0"
    public_base_url: str = "http://localhost:8000"
    log_format: Literal["json", "text"] = "text"

    session_secret: SecretStr = SecretStr("dev-only-change-me")
    session_https_only: bool = False

    # Extraction
    llm_provider: Literal["fake", "gemini"] = "fake"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"  # pinned: docs/deploy.md
    ocr_language: str = "pol+eng"
    max_upload_mb: int = 5

    # KSeF (TEST environment only)
    ksef_mode: Literal["auto", "simulator", "test"] = "auto"
    ksef_base_url: str = TEST_BASE_URL
    ksef_nip: str = DEMO_COMPANY.nip
    ksef_cert_pem: SecretStr | None = None
    ksef_key_pem: SecretStr | None = None
    ksef_key_password: SecretStr | None = None
    ksef_poll_seconds: float = 3.0
    ksef_poll_max_attempts: int = 40

    # Demo and guests
    guest_ttl_hours: int = 24
    guest_logins_per_ip_hour: int = 10
    uploads_per_ip_day: int = 15
    llm_calls_per_ip_day: int = 20
    ksef_sends_per_user_hour: int = 15
    purchase_syncs_per_user_hour: int = 6

    @field_validator("ksef_base_url")
    @classmethod
    def _test_only(cls, value: str) -> str:
        return ensure_test_environment(value)

    @property
    def ksef_configured(self) -> bool:
        return self.ksef_cert_pem is not None and self.ksef_key_pem is not None

    @property
    def effective_ksef_mode(self) -> Literal["simulator", "test"]:
        if self.ksef_mode == "auto":
            return "test" if self.ksef_configured else "simulator"
        return self.ksef_mode

    def ksef_cert_bytes(self) -> bytes:
        assert self.ksef_cert_pem is not None
        return _pem(self.ksef_cert_pem.get_secret_value())

    def ksef_key_bytes(self) -> bytes:
        assert self.ksef_key_pem is not None
        return _pem(self.ksef_key_pem.get_secret_value())

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
