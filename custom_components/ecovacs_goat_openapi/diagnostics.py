"""Diagnostics support for Ecovacs GOAT Open API."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .api import parse_nested_json
from .const import CONF_API_KEY
from .coordinator import EcovacsGoatConfigEntry

TO_REDACT = {
    CONF_API_KEY,
    "ak",
    "token",
    "password",
    # Identifiers and positions Ecovacs may send with a work state
    "deviceId",
    "did",
    "lat",
    "latitude",
    "lng",
    "lon",
    "longitude",
    "mac",
    "serial",
    "sn",
    "uid",
    "userId",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: EcovacsGoatConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    return {
        "entry": {
            "data": async_redact_data(entry.data, TO_REDACT),
            "options": dict(entry.options),
        },
        "last_update_success": coordinator.last_update_success,
        # Ecovacs nests JSON in strings, whose keys would not be redacted
        "last_data": async_redact_data(
            parse_nested_json(coordinator.data or {}), TO_REDACT
        ),
    }
