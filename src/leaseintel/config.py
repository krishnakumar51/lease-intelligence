"""Central configuration. Every setting comes from the environment / .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"))


class Settings(BaseSettings):
    # utf-8-sig: a Windows BOM must not become part of the first variable's name
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8-sig", extra="ignore"
    )

    # --- storage -----------------------------------------------------------
    data_dir: Path = Path("data")

    # --- SEC EDGAR ---------------------------------------------------------
    # SEC requires a descriptive User-Agent with a contact email,
    # e.g. "Jane Doe jane@example.com". Never hard-code it.
    sec_user_agent: str = ""
    sec_max_rps: float = 5.0  # SEC allows 10; stay well below
    sec_timeout_s: float = 30.0

    # --- LLM (any OpenAI-compatible endpoint: Groq, Gemini, Ollama) ---------
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_api_key: str = ""
    llm_model: str = "llama-3.3-70b-versatile"
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 3
    llm_max_concurrency: int = 4
    llm_requests_per_minute: int = 20
    llm_max_total_calls: int | None = None  # hard spend guard; None = unlimited

    # --- graph -------------------------------------------------------------
    graph_backend: Literal["neo4j", "memory"] = "memory"
    neo4j_uri: str = ""
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    neo4j_database: str | None = None  # Aura Free: set to the instance ID

    # --- API ---------------------------------------------------------------
    request_deadline_s: float = 90.0
    cors_origins: str = "*"
    frontend_dir: Path = Path("frontend/dist")  # built React app, served by the API if present

    @field_validator(
        "llm_base_url",
        "llm_api_key",
        "llm_model",
        "sec_user_agent",
        "neo4j_uri",
        "neo4j_user",
        "neo4j_password",
        "neo4j_database",
        mode="before",
    )
    @classmethod
    def _clean_string(cls, v: object, info: ValidationInfo) -> object:
        """Drop what copy-paste adds invisibly: zero-width characters, spaces, wrapping quotes."""
        if not isinstance(v, str):
            return v
        v = v.translate(_ZERO_WIDTH).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1].strip()
        if info.field_name == "neo4j_database" and not v:
            return None
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
