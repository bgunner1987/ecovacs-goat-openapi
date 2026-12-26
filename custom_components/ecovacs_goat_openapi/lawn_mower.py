"""Lawn mower entity for Ecovacs GOAT Open API."""

from typing import Any, override

from homeassistant.components.lawn_mower import (
    LawnMowerActivity,
    LawnMowerEntity,
    LawnMowerEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .commands import async_pause_mowing, async_return_to_base, async_start_mowing
from .const import (
    ATTR_CHARGE_STATE,
    ATTR_CLEAN_STATE,
    ATTR_ERROR_REASON,
    ATTR_STATION_STATE,
    DOCKED_STATES,
    MOWING_STATES,
    PAUSED_STATES,
    RETURNING_PAUSED_STATE,
    RETURNING_STATES,
)
from .coordinator import EcovacsGoatConfigEntry, EcovacsGoatCoordinator
from .entity import EcovacsGoatEntity

# Send commands to the mower one after the other
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EcovacsGoatConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up lawn mower entity."""
    async_add_entities([EcovacsGoatLawnMower(entry.runtime_data)])


class EcovacsGoatLawnMower(EcovacsGoatEntity, LawnMowerEntity):
    """GOAT mower entity with start, pause, and dock controls."""

    _attr_name = None
    _attr_supported_features = (
        LawnMowerEntityFeature.START_MOWING
        | LawnMowerEntityFeature.PAUSE
        | LawnMowerEntityFeature.DOCK
    )

    def __init__(self, coordinator: EcovacsGoatCoordinator) -> None:
        """Initialize the mower entity."""
        super().__init__(coordinator, "mower")

    @property
    @override
    def activity(self) -> LawnMowerActivity | None:
        """Return current mower activity from cached coordinator data."""
        if self.coordinator.data.get("has_error"):
            return LawnMowerActivity.ERROR

        if self.coordinator.local_activity_override == "mowing":
            return LawnMowerActivity.MOWING

        clean_state = self.coordinator.clean_state
        charge_state = self.coordinator.charge_state

        if clean_state in MOWING_STATES:
            return LawnMowerActivity.MOWING
        # A paused task stays paused while the mower drives home, but a machine
        # that moves must not be shown as paused.
        if charge_state in RETURNING_STATES:
            return LawnMowerActivity.RETURNING
        if clean_state in PAUSED_STATES or charge_state == RETURNING_PAUSED_STATE:
            return LawnMowerActivity.PAUSED
        if charge_state in DOCKED_STATES:
            return LawnMowerActivity.DOCKED
        if clean_state == "h":
            # "h" only says that the task ended, not where the mower is
            if self.coordinator.left_station:
                return LawnMowerActivity.IDLE
            return LawnMowerActivity.DOCKED
        return None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose raw compact state codes for automations/debugging."""
        attrs = super().extra_state_attributes
        work_state = self.coordinator.work_state
        data = self.coordinator.data
        attrs.update(
            {
                ATTR_CLEAN_STATE: work_state.get("cleanSt"),
                ATTR_CHARGE_STATE: work_state.get("chargeSt"),
                ATTR_STATION_STATE: work_state.get("stationSt"),
                "has_error": data.get("has_error"),
                ATTR_ERROR_REASON: data.get(ATTR_ERROR_REASON),
            }
        )
        return attrs

    @override
    async def async_start_mowing(self) -> None:
        """Start or resume mowing."""
        await async_start_mowing(self.coordinator, self._nickname)

    @override
    async def async_dock(self) -> None:
        """Send the documented Charge/go-start command."""
        await async_return_to_base(self.coordinator, self._nickname)

    @override
    async def async_pause(self) -> None:
        """Pause mowing and let polling confirm the resulting state."""
        await async_pause_mowing(self.coordinator, self._nickname)
