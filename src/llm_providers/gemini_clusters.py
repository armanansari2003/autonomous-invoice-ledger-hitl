import logging
from functools import lru_cache
from typing import Any, Type
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from src.config.llm import get_llm_settings

settings = get_llm_settings()
logger = logging.getLogger(__name__)


def _normalize_openrouter_base_url(raw_url: str | None) -> str | None:
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        return None
    if cleaned == "https://openrouter.ai":
        return "https://openrouter.ai/api/v1"
    return cleaned


# =========================================================================
# 1. PARSER / SUB-AGENTS CLUSTER (Primary Multimodal LLM Cluster)
# =========================================================================
@lru_cache(maxsize=1)
def get_parser_models() -> tuple[BaseChatModel, list[BaseChatModel]]:
    """
    Initializes isolated Primary and ordered Backup BaseChatModel instances
    for Multimodal Document Parsing & Sub-Agents.
    """
    primary_key = settings.google_api_key.get_secret_value().strip()
    if not primary_key:
        raise ValueError("Primary Google API Key validation failed.")

    primary_llm = ChatGoogleGenerativeAI(
        model=settings.model_name,
        temperature=settings.llm_temperature,
        google_api_key=primary_key,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )
    logger.info("Parser Primary Model initialized [%s].", settings.model_name)

    backups: list[BaseChatModel] = []

    # Tier-2 Backup: Google Gemini Backup Model
    backup_key = settings.backup_api_key.get_secret_value().strip()
    if backup_key:
        try:
            backup_llm = ChatGoogleGenerativeAI(
                model=settings.model_name_backup,
                temperature=settings.llm_temperature,
                google_api_key=backup_key,
                timeout=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
            )
            backups.append(backup_llm)
            logger.info("Parser Tier-2 Backup Model initialized [%s].", settings.model_name_backup)
        except Exception as exc:
            logger.warning("Failed to initialize Parser Tier-2 Backup Model: %s", exc)

    # Tier-3 Backup: Cross-Provider (OpenRouter / OpenAI)
    tertiary_key = (
        settings.tertiary_api_key.get_secret_value().strip()
        if settings.tertiary_api_key
        else ""
    )
    resolved_tertiary_url = _normalize_openrouter_base_url(settings.tertiary_base_url)
    if tertiary_key and settings.model_name_tertiary:
        try:
            tertiary_llm = ChatOpenAI(
                model=settings.model_name_tertiary,
                api_key=tertiary_key,
                base_url=resolved_tertiary_url,
                temperature=settings.llm_temperature,
                timeout=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
                default_headers={
                    "HTTP-Referer": "https://localhost",
                    "X-Title": "Autonomous-Document-Engine",
                },
            )
            backups.append(tertiary_llm)
            logger.info(
                "Parser Tier-3 Cross-Provider Backup initialized [%s].",
                settings.model_name_tertiary,
            )
        except Exception as exc:
            logger.warning("Failed to initialize Parser Tier-3 Backup Model: %s", exc)

    return primary_llm, backups


def get_robust_llm_cluster(
    structured_schema: Type[BaseModel] | None = None,
    tools: list[Any] | None = None,
) -> Any:
    """
    Returns a LangGraph-ready Parser LLM with multi-tier automatic fallback.
    Supports native `.with_structured_output()` and `.bind_tools()` BEFORE attaching fallbacks!
    """
    primary, backups = get_parser_models()

    primary_chain: Any = primary
    backup_chains: list[Any] = list(backups)

    if tools:
        primary_chain = primary_chain.bind_tools(tools)
        backup_chains = [b.bind_tools(tools) for b in backup_chains]

    if structured_schema:
        primary_chain = primary_chain.with_structured_output(structured_schema)
        formatted_backups: list[Any] = []
        for b in backup_chains:
            if isinstance(b, ChatOpenAI) and settings.tertiary_base_url:
                formatted_backups.append(
                    b.with_structured_output(structured_schema, method="function_calling")
                )
            else:
                formatted_backups.append(b.with_structured_output(structured_schema))
        backup_chains = formatted_backups

    if backup_chains:
        return primary_chain.with_fallbacks(backup_chains)
    return primary_chain

# =========================================================================
# 2. SUPERVISOR / VALIDATOR CLUSTER (Dedicated Load Isolation)
# =========================================================================
@lru_cache(maxsize=1)
def get_supervisor_models() -> tuple[BaseChatModel, BaseChatModel | None]:
    """
    Initializes isolated Primary and Backup BaseChatModel instances for
    the Supervisor / Validator Agent to prevent rate-limit contention.
    """
    sup_primary_key = settings.supervisor_api_key.get_secret_value()
    if not sup_primary_key:
        raise ValueError("Supervisor API Key validation failed.")

    supervisor_primary = ChatGoogleGenerativeAI(
        model=settings.model_name_supervisor,
        temperature=settings.llm_temperature,
        google_api_key=sup_primary_key,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )
    logger.info("Supervisor Primary Model initialized [%s].", settings.model_name_supervisor)

    supervisor_backup: BaseChatModel | None = None
    sup_backup_key = settings.supervisor_backup_api_key.get_secret_value()
    if sup_backup_key:
        try:
            supervisor_backup = ChatGoogleGenerativeAI(
                model=settings.model_name_supervisor_backup,
                temperature=settings.llm_temperature,
                google_api_key=sup_backup_key,
                timeout=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
            )
            logger.info(
                "Supervisor Backup Model initialized [%s].",
                settings.model_name_supervisor_backup,
            )
        except Exception as exc:
            logger.warning("Failed to initialize Supervisor Backup Model: %s", exc)

    return supervisor_primary, supervisor_backup


def get_supervisor_llm_cluster(
    structured_schema: Type[BaseModel] | None = None,
    tools: list[Any] | None = None,
) -> Any:
    """
    Returns a LangGraph-ready Supervisor LLM with automatic fallback.
    Supports native `.with_structured_output()` and `.bind_tools()` BEFORE attaching fallbacks!
    """
    primary, backup = get_supervisor_models()

    primary_chain: Any = primary
    backup_chain: Any = backup

    if tools:
        primary_chain = primary_chain.bind_tools(tools)
        if backup_chain:
            backup_chain = backup_chain.bind_tools(tools)

    if structured_schema:
        primary_chain = primary_chain.with_structured_output(structured_schema)
        if backup_chain:
            backup_chain = backup_chain.with_structured_output(structured_schema)

    if backup_chain:
        return primary_chain.with_fallbacks([backup_chain])
    return primary_chain
