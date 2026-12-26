"""Binary sensors for Ecovacs GOAT Open API."""

from typing import Any, override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import ATTR_ERROR_DETAILS, ATTR_ERROR_REASON
from .coordinator import EcovacsGoatConfigEntry, EcovacsGoatCoordinator
from .entity import EcovacsGoatEntity

# The coordinator fetches the data, so updates need no limit
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EcovacsGoatConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors."""
    async_add_entities([EcovacsGoatErrorBinarySensor(entry.runtime_data)])


class EcovacsGoatErrorBinarySensor(EcovacsGoatEntity, BinarySensorEntity):
    """Problem sensor for the mower."""

    _attr_translation_key = "error"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: EcovacsGoatCoordinator) -> None:
        """Initialize the problem sensor."""
        super().__init__(coordinator, "error")

    @property
    @override
    def is_on(self) -> bool:
        """Return true when the API payload indicates a problem."""
        return bool(self.coordinator.data.get("has_error"))

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details useful for a dashboard/debugging."""
        attrs = super().extra_state_attributes
        data = self.coordinator.data
        attrs[ATTR_ERROR_REASON] = data.get(ATTR_ERROR_REASON, "OK")
        details = data.get(ATTR_ERROR_DETAILS)
        if details:
            attrs[ATTR_ERROR_DETAILS] = details
        return attrs
