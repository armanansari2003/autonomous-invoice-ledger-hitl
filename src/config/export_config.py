from __future__ import annotations

from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class LedgerExportSettings(BaseSettings):
    """Configurable Tally Prime / Accounting ledger names (overridable via .env or API)."""

    tally_company_name: str = Field(
        default="",
        description="Optional target Tally company name for XML envelope",
    )
    tally_purchase_ledger: str = Field(
        default="Purchase Account",
        description="Default Debit ledger for invoice subtotal",
    )
    tally_tax_ledger: str = Field(
        default="Input VAT",
        description="Default Debit ledger for VAT/GST tax amount (e.g., Input VAT @ 13%)",
    )
    tally_discount_ledger: str = Field(
        default="Discount Received",
        description="Default Credit ledger when invoice has discount_amount > 0",
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

@lru_cache
def get_ledger_export_settings() -> LedgerExportSettings:
    return LedgerExportSettings()
