"""Diagnostics are useful and contain no secrets."""

import json

from homeassistant.core import HomeAssistant

from custom_components.ecovacs_goat_openapi.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import API_KEY, FakeCloud, add_entry, work_state


async def test_diagnostics(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """Keys, serial numbers and positions are redacted, also in nested JSON."""
    answer = work_state(sn="serial-1", pos=[{"lat": 48.123}])
    answer["data"] = json.dumps(answer["data"])
    cloud.state = {"json": answer}
    entry = add_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["entry"]["data"]["nickname"] == "GOAT"
    assert result["last_update_success"] is True
    assert result["last_data"]["work_state"]["cleanSt"] == "h"
    text = json.dumps(result)
    for secret in (API_KEY, "serial-1", "48.123"):
        assert secret not in text
