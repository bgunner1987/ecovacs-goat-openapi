"""Base entities for Ecovacs GOAT Open API."""

from typing import Any, override

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_BASE_URL, CONF_REGISTRY_NAME, DOMAIN
from .coordinator import EcovacsGoatCoordinator


class EcovacsGoatEntity(CoordinatorEntity[EcovacsGoatCoordinator]):
    """Base Ecovacs GOAT entity."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: EcovacsGoatCoordinator, key: str) -> None:
        """Initialize base entity."""
        super().__init__(coordinator)
        self._nickname = coordinator.nickname
        registry_name = coordinator.config_entry.data.get(
            CONF_REGISTRY_NAME, self._nickname
        )
        # Existing installations are registered with the domain in the unique ID,
        # changing it would cost them their entity IDs and history.
        self._attr_unique_id = f"{DOMAIN}_{registry_name}_{key}"  # pylint: disable=home-assistant-entity-unique-id-redundant-domain
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, registry_name)},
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
