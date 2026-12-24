from __future__ import annotations

from fastapi import APIRouter

from src.api.schemas import ChannelsStatusResponse
from src.channels.lifecycle import get_channels_health_summary

router = APIRouter(prefix="/api/v1/channels", tags=["Omnichannel Ingestion"])


@router.get(
    "/status",
    response_model=ChannelsStatusResponse,
    summary="Inspect Active Ingestion Channels (Telegram, WhatsApp, Email)",
)
async def channels_status_endpoint() -> ChannelsStatusResponse:
    """Returns live configuration and readiness status of all omnichannel entry points."""
    return ChannelsStatusResponse(**get_channels_health_summary())
