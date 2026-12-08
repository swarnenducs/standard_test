"""LLM factory and structured-output callers.

The graph depends only on `StructuredCaller`: a function that takes chat
messages and returns (parsed Pydantic object, token usage). Tests replace it
with a fake, so no test ever calls a real LLM.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Literal, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from pydantic import BaseModel

from app.config import Settings, get_settings

log = logging.getLogger(__name__)

M = TypeVar("M", bound=BaseModel)
StructuredCaller = Callable[[list[BaseMessage]], tuple[BaseModel, dict[str, Any]]]
Role = Literal["generator", "validator"]


AOAI_SCOPE = "https://cognitiveservices.azure.com/.default"


def _aad_token_provider(settings: Settings) -> Callable[[], str]:
    """Bearer-token provider for Azure OpenAI (az login / managed identity)."""
    from azure.identity import (
        AzureCliCredential,
        ChainedTokenCredential,
        DefaultAzureCredential,
        get_bearer_token_provider,
    )

    if settings.azure_openai_prefer_cli_credential:
        credential = ChainedTokenCredential(
            AzureCliCredential(), DefaultAzureCredential(exclude_interactive_browser_credential=True)
        )
    else:
        credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    return get_bearer_token_provider(credential, AOAI_SCOPE)


def build_chat_model(role: Role, settings: Settings | None = None) -> BaseChatModel:
    """Create the chat model for a role, with the configured low temperature, timeout and retries.

    Azure: a Foundry v1 endpoint (.../openai/v1) uses the OpenAI client with
    base_url; a classic endpoint uses AzureChatOpenAI. Auth is the API key, or
    az login / managed identity when AZURE_OPENAI_USE_AZ_LOGIN=true.
    """
    s = settings or get_settings()
    common: dict[str, Any] = {
        "temperature": s.llm_temperature,
        "timeout": s.llm_timeout_s,
        "max_retries": s.llm_max_retries,
    }

    if s.resolved_provider == "azure_openai":
        deployment = (
            s.azure_openai_deployment_generator if role == "generator" else s.azure_openai_deployment_validator
        ) or s.azure_openai_deployment
        missing = [
            name
            for name, val in {
                "AZURE_OPENAI_ENDPOINT": s.azure_openai_endpoint,
                "AZURE_OPENAI_API_KEY (or AZURE_OPENAI_USE_AZ_LOGIN=true)": s.azure_openai_api_key
                or s.azure_openai_use_az_login,
                "AZURE_OPENAI_DEPLOYMENT (or AZURE_OPENAI_CHAT_DEPLOYMENT_NAME)": deployment,
            }.items()
            if not val
        ]
        if missing:
            raise RuntimeError(f"Missing Azure OpenAI settings: {', '.join(missing)}")
        log.info(
            "LLM INIT | role=%s provider=azure foundry_v1=%s deployment=%s auth=%s",
            role, s.is_foundry_openai_v1, deployment, "aad_token" if s.azure_openai_use_az_login else "api_key",
        )
        if s.is_foundry_openai_v1:
            from langchain_openai import ChatOpenAI

            api_key: Any = _aad_token_provider(s) if s.azure_openai_use_az_login else s.azure_openai_api_key
            return ChatOpenAI(
                model=deployment, base_url=s.azure_openai_endpoint.rstrip("/"), api_key=api_key, **common
            )

        from langchain_openai import AzureChatOpenAI

        auth: dict[str, Any] = (
            {"azure_ad_token_provider": _aad_token_provider(s)}
            if s.azure_openai_use_az_login
            else {"api_key": s.azure_openai_api_key}
        )
        return AzureChatOpenAI(
            azure_endpoint=s.azure_openai_endpoint,
            api_version=s.azure_openai_api_version,
            azure_deployment=deployment,
            **auth,
            **common,
        )

    from langchain_openai import ChatOpenAI

    if not s.openai_api_key:
        raise RuntimeError("Missing OPENAI_API_KEY (or LLM_API_KEY), or set AZURE_OPENAI_ENDPOINT")
    log.info("LLM INIT | role=%s provider=openai model=%s", role, s.openai_model)
    return ChatOpenAI(model=s.openai_model, api_key=s.openai_api_key, **common)


def make_structured_caller(model: BaseChatModel, schema: type[M], role: str) -> StructuredCaller:
    """Wrap a chat model so it returns (schema instance, token usage)."""
    runnable = model.with_structured_output(schema, method="function_calling", include_raw=True)

    def call(messages: list[BaseMessage]) -> tuple[BaseModel, dict[str, Any]]:
        out = runnable.invoke(messages)
        usage = dict(getattr(out["raw"], "usage_metadata", None) or {})
        log.info("LLM %s token usage: %s", role, usage)
        if out.get("parsing_error") or out.get("parsed") is None:
            raise ValueError(f"{role} returned unparseable output: {out.get('parsing_error')}")
        return out["parsed"], usage

    return call


def default_callers(settings: Settings | None = None) -> tuple[StructuredCaller, StructuredCaller]:
    """Build the real (generator, validator) callers from settings."""
    from app.schemas import SQLGeneration, SQLValidation

    return (
        make_structured_caller(build_chat_model("generator", settings), SQLGeneration, "generator"),
        make_structured_caller(build_chat_model("validator", settings), SQLValidation, "validator"),
    )
