"""Central configuration. Every setting comes from the environment / .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator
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
    llm_max_total_calls: int | None = None  # cap on requests, a backstop; None = unlimited
    # Dollar budget per process; None = no budget. It needs both prices (USD per million tokens).
    llm_max_budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    llm_price_in_per_mtok: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    llm_price_out_per_mtok: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    llm_polish: bool = False  # let the LLM rephrase answers (checked; the draft is the default)

    # --- graph -------------------------------------------------------------
    graph_backend: Literal["neo4j", "memory"] = "memory"
    neo4j_uri: str = ""
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    neo4j_database: str | None = None  # Aura Free: set to the instance ID

    # --- API ---------------------------------------------------------------
    request_deadline_s: float = 90.0
    cors_origins: str = ""  # comma-separated; empty = same-origin only (no CORS headers)
    admin_token: str = ""  # X-Admin-Token for POST /documents; empty = adding documents is disabled
    ask_rate_limit_per_minute: int = 30  # POST /ask per client address; 0 = no limit
    batch_rate_limit_per_minute: int = 2  # POST /batch (up to 50 questions each); 0 = no limit
    frontend_dir: Path = Path("frontend/dist")  # built React app, served by the API if present

    @field_validator(
        "llm_max_budget_usd", "llm_price_in_per_mtok", "llm_price_out_per_mtok", mode="before"
    )
    @classmethod
    def _blank_is_unset(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator(
        "llm_base_url",
        "llm_api_key",
        "llm_model",
        "sec_user_agent",
        "neo4j_uri",
        "neo4j_user",
        "neo4j_password",
        "neo4j_database",
        "admin_token",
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
