"""Actions of the Ecovacs GOAT Open API integration."""

from collections.abc import Awaitable, Callable, Coroutine
import logging
from typing import Any

import probatio

from homeassistant.components.lawn_mower import DOMAIN as LAWN_MOWER_DOMAIN
from homeassistant.const import (
    ATTR_CONFIG_ENTRY_ID,
    CONF_EXCLUDE,
    ENTITY_MATCH_ALL,
    TargetKey,
)
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    service,
    target as target_helpers,
)

from .commands import async_pause_mowing, async_return_to_base, async_start_mowing
from .const import CONF_NICKNAME, DOMAIN
from .coordinator import EcovacsGoatConfigEntry, EcovacsGoatCoordinator
from .entity import entity_unique_id

_LOGGER = logging.getLogger(__name__)

SERVICE_START_MOWING = "start_mowing"
SERVICE_PAUSE_MOWING = "pause_mowing"
SERVICE_RETURN_TO_BASE = "return_to_base"
SERVICE_REFRESH = "refresh"

REFRESH_SCHEMA = probatio.Schema(
    {
        **cv.TARGET_SERVICE_FIELDS,
        probatio.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)
COMMAND_SCHEMA = REFRESH_SCHEMA.extend({probatio.Optional(CONF_NICKNAME): cv.string})


@callback
def _async_targeted_entries(
    hass: HomeAssistant, call: ServiceCall
) -> list[EcovacsGoatConfigEntry]:
    """Return the config entries whose mower is part of the target of the call."""
    selection = target_helpers.TargetSelection(call.data)
    target_all = call.data.get(TargetKey.ENTITY_ID) == ENTITY_MATCH_ALL
    excluded = target_helpers.async_extract_excluded_entity_ids(hass, selection)
    selected = (
        target_helpers.SelectedEntities()
        if target_all
        else target_helpers.async_extract_referenced_entity_ids(hass, selection)
    )
    entity_ids = selected.referenced | selected.indirectly_referenced
    missing = set(selected.referenced)

    entity_registry = er.async_get(hass)
    entries: list[EcovacsGoatConfigEntry] = []
    for entry in hass.config_entries.async_entries(
        DOMAIN, include_ignore=False, include_disabled=False
    ):
        for entity in er.async_entries_for_config_entry(
            entity_registry, entry.entry_id
        ):
            # An entry can have leftover entities of a mower it no longer controls:
            # older versions allowed to switch the entry to another nickname.
            if (
                entity.domain != LAWN_MOWER_DOMAIN
                or entity.unique_id != entity_unique_id(entry, "mower")
                or entity.disabled
                or entity.entity_id in excluded
            ):
                continue
            missing.discard(entity.entity_id)
            # A device that was picked directly counts even if its mower entity
            # is hidden and therefore not part of the resolved entities.
            if (
                target_all
                or entity.entity_id in entity_ids
                or entity.device_id in selection.device_ids
            ):
                entries.append(entry)
    selected.log_missing(missing, _LOGGER)
    return entries


@callback
def _async_resolve_entries(
    hass: HomeAssistant, call: ServiceCall
) -> list[EcovacsGoatConfigEntry]:
    """Return the config entry of every mower the call is meant for.

    Never guesses: if it is not clear which mower is meant, the call fails.
    """
    entry_id: str | None = call.data.get(ATTR_CONFIG_ENTRY_ID) or None
    nickname: str | None = call.data.get(CONF_NICKNAME) or None
    has_target = any(key in call.data for key in (*cv.TARGET_ID_KEYS, CONF_EXCLUDE))

    entries: list[EcovacsGoatConfigEntry]
    if has_target:
        entries = _async_targeted_entries(hass, call)
        if entry_id is not None:
            entries = [entry for entry in entries if entry.entry_id == entry_id]
        if not entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_mower_targeted"
            )
    elif entry_id is None and nickname is not None:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
    else:
        entries = [service.async_get_config_entry(hass, DOMAIN, entry_id)]

    # Without a target, the nickname may be another mower of the only account
    if nickname is not None and (has_target or len(entries) != 1):
        entries = [entry for entry in entries if entry.data[CONF_NICKNAME] == nickname]
        if len(entries) != 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="nickname_not_found",
                translation_placeholders={"nickname": nickname},
            )
    return entries


async def _async_refresh(
    coordinator: EcovacsGoatCoordinator, nickname: str, *, tracked: bool = True
) -> None:
    """Refresh the state and report if no current state was received."""
    await coordinator.async_request_refresh()
    if coordinator.is_failing:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="refresh_failed",
            translation_placeholders={"nickname": nickname},
        )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions of the integration."""

    def handler(
        command: Callable[..., Awaitable[None]],
    ) -> Callable[[ServiceCall], Coroutine[Any, Any, None]]:
        """Return an action handler that runs a command for every targeted mower."""

        async def async_handle(call: ServiceCall) -> None:
            first_error: HomeAssistantError | None = None
            for entry in _async_resolve_entries(hass, call):
                try:
                    # Raises a translated error if the entry is not loaded
                    loaded: EcovacsGoatConfigEntry = service.async_get_config_entry(
                        hass, DOMAIN, entry.entry_id
                    )
                    coordinator = loaded.runtime_data
                    nickname = call.data.get(CONF_NICKNAME) or coordinator.nickname
                    await command(
                        coordinator,
                        nickname,
                        tracked=nickname == coordinator.nickname,
                    )
                except HomeAssistantError as err:
                    # One unreachable mower must not keep the others running
                    first_error = first_error or err
            if first_error is not None:
                raise first_error

        return async_handle

    for name, command, schema in (
        (SERVICE_START_MOWING, async_start_mowing, COMMAND_SCHEMA),
        (SERVICE_PAUSE_MOWING, async_pause_mowing, COMMAND_SCHEMA),
        (SERVICE_RETURN_TO_BASE, async_return_to_base, COMMAND_SCHEMA),
        (SERVICE_REFRESH, _async_refresh, REFRESH_SCHEMA),
    ):
        hass.services.async_register(DOMAIN, name, handler(command), schema=schema)
