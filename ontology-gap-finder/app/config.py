"""Application settings, read from environment variables and `.env`.

Setting names match the Fabric-Flow-Platform app (AZURE_OPENAI_*, FABRIC_*,
LOG_LEVEL), so both apps can share one Azure Web App configuration
(see azure-webapp-settings.example.json).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Export .env into os.environ as well, so LangChain/LangSmith pick up their own
# variables (e.g. LANGSMITH_TRACING, LANGSMITH_API_KEY) without extra wiring.
load_dotenv(PROJECT_ROOT / ".env", override=False)


class Settings(BaseSettings):
    """All runtime configuration. Field names map to upper-case env vars."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True
    )

    # ---------------------------------------------------------------- LLM
    # auto: Azure OpenAI when AZURE_OPENAI_ENDPOINT is set, otherwise OpenAI.
    llm_provider: Literal["auto", "azure_openai", "openai"] = "auto"

    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_api_version: str = "2024-12-01-preview"
    azure_openai_deployment: str = ""
    azure_openai_chat_deployment_name: str = ""
    # Use az login / managed identity instead of the API key.
    azure_openai_use_az_login: bool = False
    # Prefer the Azure CLI credential before managed identity (local runs).
    azure_openai_prefer_cli_credential: bool = False
    # Optional per-call overrides; default to AZURE_OPENAI_DEPLOYMENT.
    azure_openai_deployment_generator: str = ""
    azure_openai_deployment_validator: str = ""

    # OPENAI_* or the generic LLM_* names are both accepted.
    openai_api_key: str = Field("", validation_alias=AliasChoices("OPENAI_API_KEY", "LLM_API_KEY"))
    openai_model: str = Field("gpt-4o-mini", validation_alias=AliasChoices("OPENAI_MODEL", "LLM_CHAT_MODEL"))

    # Shared by both LLM calls (generator and validator). Keep temperature low:
    # the output must be deterministic and grounded, not creative.
    llm_temperature: float = Field(0.0, ge=0.0, le=0.3)
    llm_timeout_s: float = 60
    llm_max_retries: int = 2

    # ------------------------------------------------------ Fabric SQL (execute)
    fabric_sql_server: str = ""
    fabric_sql_database: str = ""
    fabric_odbc_dsn: str = ""
    fabric_odbc_driver: str = "ODBC Driver 18 for SQL Server"
    # Prefer Azure CLI token (az login) before managed identity, for local runs.
    fabric_prefer_cli_credential: bool = True
    # true: no connection is made; a sample row is returned.
    fabric_dry_run: bool = False
    # Rows fetched and shown in the UI are always capped at FABRIC_MAX_ROWS
    # (FABRIC_TRUNCATE from Fabric-Flow-Platform is not used: a UI cannot show unlimited rows).
    fabric_max_rows: int = 100
    fabric_login_timeout_seconds: int = 30
    fabric_query_timeout_seconds: int = 120
    fabric_max_retries: int = 1
    fabric_retry_backoff_seconds: float = 2.0

    # ---------------------------------------------------------------- app
    default_ontology_file: str = "ontology.yml"
    ontology_dir: str = "data/ontology"
    prompts_file: str = "data/prompts.json"
    results_dir: str = "data/results"
    max_concurrency: int = 1  # prompts run in parallel within one batch
    ui_concurrency_limit: int = 4  # batches (users) running at the same time
    log_level: str = "INFO"
    langsmith_tracing: bool = False

    @model_validator(mode="after")
    def _defaults(self) -> "Settings":
        # Same rule as Fabric-Flow-Platform: the chat deployment name fills in
        # AZURE_OPENAI_DEPLOYMENT when that is not set.
        if not self.azure_openai_deployment and self.azure_openai_chat_deployment_name:
            self.azure_openai_deployment = self.azure_openai_chat_deployment_name
        return self

    @property
    def resolved_provider(self) -> Literal["azure_openai", "openai"]:
        """The LLM provider actually used."""
        if self.llm_provider != "auto":
            return self.llm_provider
        return "azure_openai" if self.azure_openai_endpoint else "openai"

    @property
    def is_foundry_openai_v1(self) -> bool:
        """Azure AI Foundry v1 endpoint (.../openai/v1): use the OpenAI client with base_url."""
        endpoint = self.azure_openai_endpoint.rstrip("/")
        return endpoint.endswith("/openai/v1") or "services.ai.azure.com" in endpoint

    @property
    def fabric_configured(self) -> bool:
        return bool(self.fabric_dry_run or self.fabric_odbc_dsn or (self.fabric_sql_server and self.fabric_sql_database))

    def path(self, value: str) -> Path:
        """Resolve a configured path relative to the project root."""
        p = Path(value)
        return p if p.is_absolute() else PROJECT_ROOT / p


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()
