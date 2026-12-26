"""Config flow for Ecovacs GOAT Open API."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    EcovacsGoatApiClient,
    EcovacsGoatApiError,
    EcovacsGoatAuthError,
    EcovacsGoatInvalidHostError,
    extract_device_id,
    extract_device_nickname,
    normalize_base_url,
)
from .const import (
    CONF_API_KEY,
    CONF_BASE_URL,
    CONF_NICKNAME,
    CONF_REGISTRY_NAME,
    DEFAULT_BASE_URL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

API_KEY_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
)

SETUP_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_API_KEY): API_KEY_SELECTOR,
        probatio.Optional(CONF_BASE_URL, default=DEFAULT_BASE_URL): TextSelector(),
    }
)
REAUTH_SCHEMA = probatio.Schema({probatio.Required(CONF_API_KEY): API_KEY_SELECTOR})
RECONFIGURE_SCHEMA = SETUP_SCHEMA.extend(
    {probatio.Required(CONF_NICKNAME): TextSelector()}
)


class EcovacsGoatConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Ecovacs GOAT Open API."""

    VERSION = 1
    MINOR_VERSION = 6

    def __init__(self) -> None:
        """Initialize flow."""
        self._user_input: dict[str, Any] = {}
        self._choices: dict[str, str] = {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = await self._async_validate(user_input)
            if not errors:
                self._user_input = user_input
                if len(self._choices) == 1:
                    return await self._async_create_entry(next(iter(self._choices)))
                return await self.async_step_select_device()

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(SETUP_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_select_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user select one device if the API key exposes multiple devices."""
        if user_input is not None:
            return await self._async_create_entry(user_input[CONF_NICKNAME])

        return self.async_show_form(
            step_id="select_device",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_NICKNAME): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=nickname, label=label)
                                for nickname, label in self._choices.items()
                            ]
                        )
                    )
                }
            ),
        )

    async def _async_create_entry(self, nickname: str) -> ConfigFlowResult:
        """Create the entry of a mower, once per mower."""
        # The nickname is the only identifier the Open API has for a mower
        await self.async_set_unique_id(nickname)
        self._abort_if_unique_id_configured()
        self._async_abort_entries_match({CONF_NICKNAME: nickname})
        return self.async_create_entry(
            title=nickname,
            data={**self._user_input, CONF_NICKNAME: nickname},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication after Ecovacs rejected the API key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = await self._async_validate({**entry.data, **user_input})
            if not errors and entry.data[CONF_NICKNAME] not in self._choices:
                errors[CONF_API_KEY] = "wrong_account"
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_KEY: user_input[CONF_API_KEY]}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"nickname": entry.data[CONF_NICKNAME]},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the API key, the host or the nickname without a new entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = await self._async_validate(user_input)
            nickname = user_input[CONF_NICKNAME]
            old_nickname = entry.data[CONF_NICKNAME]
            if not errors:
                if nickname not in self._choices:
                    errors[CONF_NICKNAME] = "device_not_found"
                elif nickname != old_nickname:
                    self._async_abort_entries_match({CONF_NICKNAME: nickname})
                    if old_nickname in self._choices:
                        # Not renamed: this is a second mower of the account
                        errors[CONF_NICKNAME] = "wrong_device"
                    else:
                        # The entities stay registered with the first nickname
                        user_input = {
                            CONF_REGISTRY_NAME: old_nickname,
                            **entry.data,
                            **user_input,
                        }
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA, user_input or entry.data
            ),
            errors=errors,
        )

    async def _async_validate(self, user_input: dict[str, Any]) -> dict[str, str]:
        """Read the devices of the account, normalize the host, return the errors."""
        try:
            user_input[CONF_BASE_URL] = normalize_base_url(
                user_input.get(CONF_BASE_URL, DEFAULT_BASE_URL)
            )
            devices = await EcovacsGoatApiClient(
                session=async_get_clientsession(self.hass),
                api_key=user_input[CONF_API_KEY],
                base_url=user_input[CONF_BASE_URL],
            ).async_get_device_list()
        except EcovacsGoatInvalidHostError:
            return {CONF_BASE_URL: "invalid_host"}
        except EcovacsGoatAuthError:
            return {CONF_API_KEY: "invalid_auth"}
        except EcovacsGoatApiError as err:
            _LOGGER.debug("Ecovacs Open API validation failed: %s", err)
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error while reading the Ecovacs devices")
            return {"base": "unknown"}

        self._choices = _device_choices(devices)
        return {} if self._choices else {"base": "no_devices"}


def _device_choices(devices: list[dict[str, Any]]) -> dict[str, str]:
    """Return device choices keyed by nickname."""
    choices: dict[str, str] = {}
    for device in devices:
        nickname = extract_device_nickname(device)
        if not nickname:
            continue
        device_id = extract_device_id(device, nickname)
        choices[nickname] = f"{nickname} ({device_id})"
    return choices
