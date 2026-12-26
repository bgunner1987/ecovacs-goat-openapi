"""Base entities for Ecovacs GOAT Open API."""

from typing import Any, override

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_BASE_URL, CONF_NICKNAME, CONF_REGISTRY_NAME, DOMAIN
from .coordinator import EcovacsGoatConfigEntry, EcovacsGoatCoordinator


def registry_name(entry: EcovacsGoatConfigEntry) -> str:
    """Return the nickname the device and the entities are registered with."""
    name: str = entry.data.get(CONF_REGISTRY_NAME, entry.data[CONF_NICKNAME])
    return name


def entity_unique_id(entry: EcovacsGoatConfigEntry, key: str) -> str:
    """Return the unique ID of an entity of the entry."""
    # Existing installations are registered with the domain in the unique ID,
    # changing it would cost them their entity IDs and history.
    return f"{DOMAIN}_{registry_name(entry)}_{key}"


class EcovacsGoatEntity(CoordinatorEntity[EcovacsGoatCoordinator]):
    """Base Ecovacs GOAT entity."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: EcovacsGoatCoordinator, key: str) -> None:
        """Initialize base entity."""
        super().__init__(coordinator)
        self._nickname = coordinator.nickname
        self._attr_unique_id = entity_unique_id(coordinator.config_entry, key)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, registry_name(coordinator.config_entry))},
            manufacturer="Ecovacs",
            name=self._nickname,
            model="GOAT A1600 RTK",
            configuration_url="https://open.ecovacs.com/",
        )

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return common extra attributes."""
        return {
            "nickname": self._nickname,
            "api_host": self.coordinator.config_entry.data.get(CONF_BASE_URL),
        }
