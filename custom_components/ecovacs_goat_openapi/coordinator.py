"""Data coordinator for the Ecovacs GOAT Open API integration."""

from datetime import datetime, timedelta
import logging
from typing import Any, override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)
from homeassistant.util import dt as dt_util

from .api import (
    WORK_STATE_CODE_KEYS,
    EcovacsGoatApiClient,
    EcovacsGoatApiError,
    EcovacsGoatAuthError,
    EcovacsGoatTransientError,
    extract_error_info,
    extract_work_state,
    is_transient_api_error,
    normalized_errno,
    temporary_work_state_error,
)
from .const import (
    ATTR_ERROR_DETAILS,
    ATTR_ERROR_REASON,
    ATTR_LAST_RESPONSE,
    CONF_NICKNAME,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL_SECONDS,
    DOCKED_STATES,
    DOMAIN,
    MAX_STATE_AGE,
    MIN_SCAN_INTERVAL_SECONDS,
    MOWING_STATES,
    PAUSED_STATES,
    RETURNING_PAUSED_STATE,
    RETURNING_STATES,
)

_LOGGER = logging.getLogger(__name__)

type EcovacsGoatConfigEntry = ConfigEntry[EcovacsGoatCoordinator]


class EcovacsGoatCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Keep the GOAT mower state in memory for entities."""

    config_entry: EcovacsGoatConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        api: EcovacsGoatApiClient,
        entry: EcovacsGoatConfigEntry,
    ) -> None:
        """Initialize the coordinator."""
        self.api = api
        self.nickname: str = entry.data[CONF_NICKNAME]
        self._local_activity_override: str | None = None
        self._local_activity_override_until: datetime | None = None
        self._last_work_state_error: tuple[int, str] | None = None
        self._invalid_work_state_logged = False
        self._failing_since: datetime | None = None
        # Whether the mower was seen outside of its station since it last charged.
        # A full battery may be reported like a stop on the lawn (h and i).
        self.left_station = False
        # The interval was an option of older versions; a stored value still counts.
        seconds = int(
            entry.options.get(
                CONF_SCAN_INTERVAL,
                entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_SECONDS),
            )
        )
        self._regular_interval = timedelta(
            seconds=max(MIN_SCAN_INTERVAL_SECONDS, seconds)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{self.nickname}",
            update_interval=self._regular_interval,
        )

    @property
    def work_state(self) -> dict[str, Any]:
        """Return the last known work state."""
        work_state = (self.data or {}).get("work_state")
        return work_state if isinstance(work_state, dict) else {}

    @property
    def clean_state(self) -> str:
        """Return the last known mowing code in lowercase."""
        return str(self.work_state.get("cleanSt", "")).lower()

    @property
    def charge_state(self) -> str:
        """Return the last known charging code in lowercase."""
        return str(self.work_state.get("chargeSt", "")).lower()

    @property
    def is_failing(self) -> bool:
        """Return if the last update brought no current state."""
        return self._failing_since is not None or not self.last_update_success

    @property
    def local_activity_override(self) -> str | None:
        """Return the active local override or clear it if expired."""
        if self._local_activity_override_until is None:
            return None
        if dt_util.utcnow() >= self._local_activity_override_until:
            self.async_set_local_activity(None)
            return None
        return self._local_activity_override

    def async_set_local_activity(
        self, activity: str | None, *, seconds: int = 90
    ) -> None:
        """Temporarily prefer a command-confirmed activity over stale cloud state."""
        if activity is None:
            self._local_activity_override = None
            self._local_activity_override_until = None
            return
        self._local_activity_override = activity
        self._local_activity_override_until = dt_util.utcnow() + timedelta(
            seconds=max(15, seconds)
        )

    def _data_during_failure(self) -> dict[str, Any] | None:
        """Note a failed update and return the last state while it is still usable."""
        now = dt_util.utcnow()
        if self._failing_since is None:
            self._failing_since = now
        if (
            not self.work_state
            # Entities that are already unavailable do not return with old data
            or not self.last_update_success
            or now - self._failing_since >= MAX_STATE_AGE
        ):
            self.update_interval = self._regular_interval
            return None
        # With a long interval the next update would come too late to notice that
        # the state is no longer usable. The second makes up for the rounding.
        self.update_interval = min(
            self._regular_interval,
            self._failing_since + MAX_STATE_AGE - now + timedelta(seconds=1),
        )
        return self.data

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from Ecovacs."""
        try:
            response = await self.api.async_get_work_state(self.nickname)
        except EcovacsGoatAuthError as err:
            self._data_during_failure()
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except EcovacsGoatTransientError as err:
            return self._handle_transient_error(str(err), err)
        except EcovacsGoatApiError as err:
            self._data_during_failure()
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        message = response.get("msg", response.get("message"))
        if is_transient_api_error(response):
            return self._handle_transient_error(str(message))

        work_state = extract_work_state(response)
        code = response.get("code", response.get("status"))
        query_variant = response.get("_ha_work_state_query")
        attempts = response.get("_ha_work_state_attempts", [])

        temporary_error = temporary_work_state_error(work_state)
        if temporary_error is not None:
            return self._handle_temporary_error(*temporary_error)

        if not any(key in work_state for key in WORK_STATE_CODE_KEYS):
            return self._handle_invalid_work_state(response, work_state)

        clean_state = str(work_state.get("cleanSt", "")).lower()
        override_activity = self.local_activity_override
        if override_activity == "mowing" and clean_state in {"s", "r"}:
            self.async_set_local_activity(None)
            override_activity = None

        # After a long outage the coordinator itself logs the recovery
        if self._last_work_state_error is not None and self.last_update_success:
            _LOGGER.info("Ecovacs GOAT %s is reachable again", self.nickname)
        self._last_work_state_error = None
        self._invalid_work_state_logged = False
        self._failing_since = None
        self.update_interval = self._regular_interval

        charge_state = str(work_state.get("chargeSt", "")).lower()
        if charge_state in DOCKED_STATES:
            self.left_station = False
        elif (
            clean_state in MOWING_STATES | PAUSED_STATES
            or charge_state in RETURNING_STATES | {RETURNING_PAUSED_STATE}
        ):
            self.left_station = True

        error_info = extract_error_info(response, work_state)
        _LOGGER.debug(
            "Valid Ecovacs GOAT work-state for %s: variant=%s code=%s available_keys=%s",
            self.nickname,
            query_variant,
            code,
            sorted(key for key in work_state if key in WORK_STATE_CODE_KEYS),
        )

        return {
            "work_state": work_state,
            "api_code": code,
            "api_message": message,
            "api_status": "ok" if code in (0, "0", None) else "api_error",
            "query_variant": query_variant,
            "query_attempts": attempts,
            "local_activity_override": override_activity,
            "has_error": error_info.is_error,
            ATTR_ERROR_REASON: error_info.reason,
            ATTR_ERROR_DETAILS: error_info.details,
            ATTR_LAST_RESPONSE: response,
        }

    def _handle_transient_error(
        self, message: str, err: Exception | None = None
    ) -> dict[str, Any]:
        """Keep the last state during a short outage of the cloud."""
        if (data := self._data_during_failure()) is not None:
            _LOGGER.debug(
                "Transient Ecovacs GOAT work-state failure for %s (%s); "
                "cached state retained",
                self.nickname,
                message,
            )
            return data
        raise UpdateFailedUnreachable(
            translation_domain=DOMAIN,
            translation_key="cloud_unreachable",
            translation_placeholders={"error": message},
        ) from err

    def _handle_temporary_error(self, errno: int, error_kind: str) -> dict[str, Any]:
        """Keep the last state while the cloud cannot reach the mower for a moment."""
        previous_error = self._last_work_state_error
        self._last_work_state_error = (errno, error_kind)
        data = self._data_during_failure()
        # Without usable data, the coordinator reports the outage. Avoid logging
        # the first failure twice.
        if self._last_work_state_error != previous_error and (
            data is not None or previous_error is not None
        ):
            _LOGGER.info(
                "Ecovacs GOAT %s is offline (errno=%s)"
                if error_kind == "offline"
                else "Ecovacs GOAT %s communication timeout (errno=%s)",
                self.nickname,
                errno,
            )
        else:
            _LOGGER.debug(
                "Ecovacs GOAT %s remains unavailable (%s, errno=%s)",
                self.nickname,
                error_kind,
                errno,
            )
        if data is not None:
            return data
        raise UpdateFailedUnreachable(
            translation_domain=DOMAIN,
            translation_key="mower_offline"
            if error_kind == "offline"
            else "mower_timeout",
            translation_placeholders={"errno": str(errno)},
        )

    def _handle_invalid_work_state(
        self, response: dict[str, Any], work_state: dict[str, Any]
    ) -> dict[str, Any]:
        """Report an answer without state codes, which needs a look at the API."""
        # Unknown failures and true schema changes must remain visible. They also
        # break a known temporary-failure episode without being reported as a
        # successful recovery.
        self._last_work_state_error = None
        details = (
            f"ret={work_state.get('ret')} "
            f"errno={normalized_errno(work_state.get('errno'))} "
            f"code={response.get('code', response.get('status'))} "
            f"variant={response.get('_ha_work_state_query')} "
            f"response_type={type(response.get('data')).__name__} "
            f"available_keys={sorted(work_state)}"
        )
        data = self._data_during_failure()
        if data is None:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_work_state",
                translation_placeholders={"details": details},
            )
        _LOGGER.log(
            logging.DEBUG if self._invalid_work_state_logged else logging.WARNING,
            "Ecovacs GOAT work-state response for %s did not contain "
            "cleanSt/chargeSt/stationSt: %s",
            self.nickname,
            details,
        )
        self._invalid_work_state_logged = True
        return data
