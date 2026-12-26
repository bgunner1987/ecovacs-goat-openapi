"""Mower commands shared by the lawn mower entity and the domain actions.

Every command raises when Ecovacs did not confirm it, so that automations never
continue as if a machine with blades had been paused or sent home.
"""

from collections.abc import Awaitable
from typing import Any

from homeassistant.exceptions import HomeAssistantError

from .api import (
    EcovacsGoatApiError,
    EcovacsGoatAuthError,
    EcovacsGoatOfflineError,
    EcovacsGoatTransientError,
)
from .const import CLEAN_ACTION_PAUSE, DOMAIN
from .coordinator import EcovacsGoatCoordinator


async def _async_send(
    command: Awaitable[Any], nickname: str, rejected_key: str
) -> None:
    """Await a command and translate its errors for the user."""
    try:
        await command
    except EcovacsGoatAuthError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_invalid_auth",
            translation_placeholders={"nickname": nickname},
        ) from err
    except EcovacsGoatOfflineError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_offline",
            translation_placeholders={"nickname": nickname},
        ) from err
    except EcovacsGoatTransientError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_unconfirmed",
            translation_placeholders={"nickname": nickname, "error": str(err)},
        ) from err
    except EcovacsGoatApiError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=rejected_key,
            translation_placeholders={"nickname": nickname, "error": str(err)},
        ) from err


async def async_start_mowing(
    coordinator: EcovacsGoatCoordinator, nickname: str, *, tracked: bool = True
) -> None:
    """Start mowing, or resume a paused task.

    `tracked` is False when the nickname belongs to another mower than the one
    of the coordinator. Its state is unknown then and must not be changed.
    """
    resume = tracked and coordinator.clean_state == CLEAN_ACTION_PAUSE
    await _async_send(
        coordinator.api.async_start_mowing(nickname, resume=resume),
        nickname,
        "start_rejected",
    )
    if tracked:
        coordinator.async_set_local_activity("mowing", seconds=90)
    await coordinator.async_request_refresh()


async def async_pause_mowing(
    coordinator: EcovacsGoatCoordinator, nickname: str, *, tracked: bool = True
) -> None:
    """Pause mowing and let polling confirm the resulting state."""
    await _async_send(
        coordinator.api.async_pause_mowing(nickname), nickname, "pause_rejected"
    )
    if tracked:
        coordinator.async_set_local_activity(None)
    await coordinator.async_request_refresh()


async def async_return_to_base(
    coordinator: EcovacsGoatCoordinator, nickname: str, *, tracked: bool = True
) -> None:
    """Send the mower to its station and let polling confirm the resulting state."""
    await _async_send(
        coordinator.api.async_return_to_base(nickname), nickname, "return_rejected"
    )
    if tracked:
        coordinator.async_set_local_activity(None)
    await coordinator.async_request_refresh()
