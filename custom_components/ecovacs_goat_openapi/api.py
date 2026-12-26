"""Client and payload helpers for the Ecovacs Open API / MCP robot endpoints."""

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
import json
import logging
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

from aiohttp import (
    ClientError,
    ClientResponse,
    ClientResponseError,
    ClientSession,
    ClientTimeout,
)

from .const import (
    API_TIMEOUT_SECONDS,
    CLEAN_ACTION_PAUSE,
    CLEAN_ACTION_RESUME,
    CLEAN_ACTION_START,
    DEFAULT_BASE_URL,
    ENDPOINT_ROBOT_CTL,
    ENDPOINT_ROBOT_DEVICE_LIST,
)

_LOGGER = logging.getLogger(__name__)

ERRNO_OFFLINE = 4200
ERRNO_COMMUNICATION_TIMEOUT = 10004
_TEMPORARY_WORK_STATE_ERRORS = {
    ERRNO_OFFLINE: "offline",
    ERRNO_COMMUNICATION_TIMEOUT: "communication_timeout",
}

# Keys this client adds to a response. They describe the request, not the mower.
_LOCAL_KEY_PREFIX = "_ha_"


class EcovacsGoatApiError(Exception):
    """Raised when the Ecovacs Open API returns an error."""


class EcovacsGoatAuthError(EcovacsGoatApiError):
    """Raised when authentication fails."""


class EcovacsGoatTransientError(EcovacsGoatApiError):
    """Raised for a temporary network or upstream-server failure."""


class EcovacsGoatOfflineError(EcovacsGoatApiError):
    """Raised when Ecovacs reports that the mower is offline."""


class EcovacsGoatInvalidHostError(EcovacsGoatApiError):
    """Raised when the configured API host is not a valid URL."""


@dataclass(frozen=True)
class ErrorInfo:
    """Compact error/problemdetection result."""

    is_error: bool
    reason: str
    details: dict[str, Any]


def normalize_base_url(base_url: str) -> str:
    """Normalize portal/API URLs to the bare API host."""
    raw = (base_url or "").strip() or DEFAULT_BASE_URL
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"

    try:
        parsed = urlsplit(raw)
        # Reading the port is what validates it
        valid = bool(parsed.hostname) and parsed.port != 0
    except ValueError:
        valid = False
    if not valid:
        raise EcovacsGoatInvalidHostError("Invalid Ecovacs API host")

    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def normalize_api_key(api_key: str) -> str:
    """Extract a raw AK/API key from common pasted formats."""
    raw = (api_key or "").strip().strip('"').strip("'")
    if not raw:
        return ""

    if raw.startswith(("http://", "https://")):
        parsed = urlsplit(raw)
        query = parse_qs(parsed.query)
        for key in ("ak", "ECO_API_KEY", "api_key"):
            if query.get(key):
                return query[key][0].strip().strip('"').strip("'")

    for prefix in ("ECO_API_KEY=", "API_KEY=", "ak=", "api_key="):
        if raw.startswith(prefix):
            return raw[len(prefix) :].strip().strip('"').strip("'")

    for marker in (
        '"ECO_API_KEY"',
        "'ECO_API_KEY'",
        '"ak"',
        "'ak'",
        '"api_key"',
        "'api_key'",
    ):
        if marker in raw and ":" in raw:
            after = raw.split(marker, 1)[1].split(":", 1)[1].lstrip()
            quote = after[:1]
            if quote in {'"', "'"}:
                return after[1:].split(quote, 1)[0].strip()

    return raw


class EcovacsGoatApiClient:
    """Small async client for the Ecovacs Open API robot endpoints."""

    def __init__(self, session: ClientSession, api_key: str, base_url: str) -> None:
        """Initialize the API client."""
        self._session = session
        self._api_key = normalize_api_key(api_key)
        self._base_url = normalize_base_url(base_url)
        self._preferred_work_state_variant: str | None = None

    @property
    def base_url(self) -> str:
        """Return configured API base URL."""
        return self._base_url

    async def async_get_device_list(self) -> list[dict[str, Any]]:
        """Return all devices bound to the API key."""
        response = await self._request(ENDPOINT_ROBOT_DEVICE_LIST, {}, method="get")
        data = response.get("data")
        if not isinstance(data, list):
            return []

        devices: list[dict[str, Any]] = []
        for item in data:
            if isinstance(item, str) and item.strip():
                nickname = item.strip()
                devices.append(
                    {
                        "nickname": nickname,
                        "nickName": nickname,
                        "name": nickname,
                        "deviceId": nickname,
                        "source_shape": "nickname_string",
                    }
                )
            elif isinstance(item, dict):
                if name := extract_device_nickname(item):
                    devices.append(
                        {"nickname": name, "nickName": name, "name": name, **item}
                    )
        return devices

    async def async_get_work_state(self, nickname: str) -> dict[str, Any]:
        """Return raw working status.

        The official MCP example uses POST with `nickName`. Read-only fallback
        variants are kept because the API has been inconsistent between regions
        and product families. No movement/stop/dock command is sent here.
        """
        variants: tuple[tuple[str, str, dict[str, str]], ...] = (
            (
                "post_nickName",
                "post",
                {"nickName": nickname, "cmd": "GetWorkState", "act": ""},
            ),
            (
                "post_nickname",
                "post",
                {"nickname": nickname, "cmd": "GetWorkState", "act": ""},
            ),
            (
                "get_nickName",
                "get",
                {"nickName": nickname, "cmd": "GetWorkState", "act": ""},
            ),
            (
                "get_nickname",
                "get",
                {"nickname": nickname, "cmd": "GetWorkState", "act": ""},
            ),
        )
        if self._preferred_work_state_variant:
            variants = tuple(
                sorted(
                    variants,
                    key=lambda item: item[0] != self._preferred_work_state_variant,
                )
            )
        main_variant = variants[0][0]
        main_variant_transient = False
        attempts: list[dict[str, Any]] = []
        last_response: dict[str, Any] | None = None
        last_error: EcovacsGoatApiError | None = None

        for label, method, payload in variants:
            max_attempts = 2 if label == main_variant else 1
            for attempt in range(max_attempts):
                try:
                    response = await self._request(
                        ENDPOINT_ROBOT_CTL,
                        payload,
                        method=method,
                        raise_api_error=False,
                    )
                except EcovacsGoatAuthError:
                    raise
                except EcovacsGoatApiError as err:
                    last_error = err
                    transient = isinstance(err, EcovacsGoatTransientError)
                    summary: dict[str, Any] = {
                        "variant": label,
                        "attempt": attempt + 1,
                        "error_type": type(err).__name__,
                    }
                else:
                    if _is_auth_api_error(response):
                        raise EcovacsGoatAuthError(_api_message(response))
                    last_response = response
                    work_state = extract_work_state(response)
                    transient = is_transient_api_error(response)
                    summary = _summarize_attempt(label, response, work_state)
                    summary["attempt"] = attempt + 1
                    if not transient and (
                        _has_work_state_values(work_state)
                        # A variant that worked before understood the request, so
                        # asking an unreachable mower three more times is useless.
                        or (
                            label == self._preferred_work_state_variant
                            and temporary_work_state_error(work_state) is not None
                        )
                    ):
                        self._preferred_work_state_variant = label
                        _LOGGER.debug(
                            "Ecovacs GOAT work-state variant succeeded: %s", label
                        )
                        return {
                            **response,
                            "_ha_work_state_query": label,
                            "_ha_work_state_attempts": [*attempts, summary],
                        }

                if transient:
                    summary["transient"] = True
                attempts.append(summary)
                if not transient:
                    break
                if label == main_variant:
                    main_variant_transient = True
                if attempt + 1 < max_attempts:
                    _LOGGER.debug(
                        "Retrying transient Ecovacs GOAT work-state error: "
                        "variant=%s attempt=%s",
                        label,
                        attempt + 1,
                    )
                    await asyncio.sleep(0.25)

        # If the main variant only failed temporarily, a fallback variant that is
        # not supported at all does not turn this into a permanent error.
        if (
            last_error is not None
            and not isinstance(last_error, EcovacsGoatTransientError)
            and not main_variant_transient
        ):
            raise last_error

        if last_response is not None:
            return {
                **last_response,
                "_ha_work_state_query": "no_variant_returned_work_state",
                "_ha_work_state_attempts": attempts,
            }

        if isinstance(last_error, EcovacsGoatTransientError):
            raise last_error
        raise EcovacsGoatTransientError("Ecovacs Open API is temporarily unavailable")

    async def async_start_mowing(
        self, nickname: str, *, resume: bool = False
    ) -> dict[str, Any]:
        """Start or resume mowing via the official Clean command."""
        return await self._async_command(
            nickname, "Clean", CLEAN_ACTION_RESUME if resume else CLEAN_ACTION_START
        )

    async def async_pause_mowing(self, nickname: str) -> dict[str, Any]:
        """Pause mowing via the official Clean command."""
        return await self._async_command(nickname, "Clean", CLEAN_ACTION_PAUSE)

    async def async_return_to_base(self, nickname: str) -> dict[str, Any]:
        """Ask the mower to return to its charging station."""
        return await self._async_command(
            nickname, "Charge", "go-start", retry_transient=True
        )

    async def _async_command(
        self, nickname: str, cmd: str, act: str, *, retry_transient: bool = False
    ) -> dict[str, Any]:
        """Send a command and only return if Ecovacs confirmed it."""
        response = await self._request(
            ENDPOINT_ROBOT_CTL,
            {"nickName": nickname, "cmd": cmd, "act": act},
            method="post",
            retry_transient=retry_transient,
        )
        _raise_for_failed_command(response)
        return response

    async def _request(
        self,
        endpoint: str,
        payload: dict[str, Any],
        method: str,
        *,
        raise_api_error: bool = True,
        retry_transient: bool = False,
    ) -> dict[str, Any]:
        """Call the API and normalize errors."""
        if not self._api_key:
            raise EcovacsGoatAuthError("The API key is empty")

        url = f"{self._base_url}/{endpoint.lstrip('/')}"
        string_payload = {key: str(value) for key, value in payload.items()}

        timeout = ClientTimeout(total=API_TIMEOUT_SECONDS)

        max_attempts = 2 if retry_transient else 1
        for attempt in range(max_attempts):
            try:
                _LOGGER.debug(
                    "Calling Ecovacs Open API: method=%s endpoint=%s payload_keys=%s attempt=%s",
                    method.upper(),
                    endpoint,
                    sorted(string_payload),
                    attempt + 1,
                )
                if method == "get":
                    async with self._session.get(
                        url,
                        params={**string_payload, "ak": self._api_key},
                        timeout=timeout,
                    ) as response:
                        data = await self._read_json(response)
                else:
                    async with self._session.post(
                        url,
                        json={**string_payload, "ak": self._api_key},
                        headers={"Content-Type": "application/json"},
                        timeout=timeout,
                    ) as response:
                        data = await self._read_json(response)
                break
            # The aiohttp errors are not chained: their text contains the URL, and
            # the URL of a GET request contains the API key.
            except ClientResponseError as err:
                if err.status in (401, 403):
                    raise EcovacsGoatAuthError(
                        "Ecovacs Open API rejected the API key"
                    ) from None
                if err.status not in (502, 503, 504):
                    raise EcovacsGoatApiError(f"HTTP error {err.status}") from None
                transient = EcovacsGoatTransientError(f"HTTP error {err.status}")
            except TimeoutError:
                transient = EcovacsGoatTransientError("Timeout")
            except ClientError as err:
                transient = EcovacsGoatTransientError(
                    f"Connection error ({type(err).__name__})"
                )
            if attempt + 1 >= max_attempts:
                raise transient from None
            await asyncio.sleep(0.25 * (attempt + 1))

        work_state = extract_work_state(data)
        _LOGGER.debug(
            "Ecovacs Open API response: code=%s data_type=%s data_shape=%s work_state_keys=%s",
            data.get("code", data.get("status")),
            type(data.get("data")).__name__,
            _response_data_shape(data),
            sorted(key for key in work_state if key in WORK_STATE_CODE_KEYS),
        )
        if raise_api_error:
            self._raise_for_api_error(data)
        return data

    async def _read_json(self, response: ClientResponse) -> dict[str, Any]:
        """Read JSON and raise useful errors."""
        response.raise_for_status()
        try:
            data = await response.json(content_type=None)
        except ValueError:
            _LOGGER.debug(
                "Unexpected non-JSON Ecovacs response: status=%s", response.status
            )
            raise EcovacsGoatApiError(
                f"The answer is not JSON. Is {DEFAULT_BASE_URL} entered as API host?"
            ) from None
        if not isinstance(data, dict):
            raise EcovacsGoatApiError("Ecovacs Open API sent an unexpected answer")
        return data

    @staticmethod
    def _raise_for_api_error(data: dict[str, Any]) -> None:
        """Raise an exception if the API response indicates an error."""
        code_int = _api_code(data)
        if code_int == 0:
            return
        message = _api_message(data)
        if _is_auth_api_error(data):
            raise EcovacsGoatAuthError(message)
        if is_transient_api_error(data):
            raise EcovacsGoatTransientError(message)
        raise EcovacsGoatApiError(message)


_SUCCESS_VALUES = {"0", "ok", "success", "true"}


def _api_code(data: dict[str, Any]) -> int:
    """Return a normalized outer API result code."""
    code = data.get("code") if "code" in data else data.get("status")
    if code is None or str(code).strip().lower() in _SUCCESS_VALUES:
        return 0
    try:
        return int(code)
    except TypeError, ValueError:
        return -1


def _iter_dicts(value: Any, depth: int = 0) -> Iterator[dict[str, Any]]:
    """Yield every dictionary of a payload, including those in JSON strings."""
    if depth > 8:
        return
    value = _parse_json_if_string(value)
    if isinstance(value, dict):
        yield value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _iter_dicts(item, depth + 1)


def _raise_for_failed_command(data: dict[str, Any]) -> None:
    """Raise unless the answer to a command confirms that it was accepted.

    Ecovacs also answers with the outer code 0 when the mower did not get the
    command. Only the nested `ret` and `errno` values tell the truth then.
    """
    if _is_auth_api_error(data):
        raise EcovacsGoatAuthError(_api_message(data))

    confirmed = data.get("code", data.get("status")) is not None
    for item in _iter_dicts(data):
        ret = "" if item.get("ret") is None else str(item["ret"]).strip().lower()
        errno = normalized_errno(item.get("errno"))
        if ret in _SUCCESS_VALUES:
            confirmed = True
            continue
        if not ret and not errno:
            continue
        if errno == ERRNO_OFFLINE:
            raise EcovacsGoatOfflineError(f"The mower is offline (errno={errno})")
        message = f"ret={ret or None}, errno={errno}, msg={item.get('msg')}"
        if errno == ERRNO_COMMUNICATION_TIMEOUT:
            raise EcovacsGoatTransientError(message)
        raise EcovacsGoatApiError(message)

    if not confirmed:
        raise EcovacsGoatTransientError("The answer contains no result")


def normalized_errno(value: Any) -> int | None:
    """Normalize Ecovacs errno values that may arrive as strings."""
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def temporary_work_state_error(work_state: dict[str, Any]) -> tuple[int, str] | None:
    """Return a known temporary mower communication failure, if present."""
    if str(work_state.get("ret", "")).strip().lower() != "fail":
        return None
    errno = normalized_errno(work_state.get("errno"))
    if errno is None or errno not in _TEMPORARY_WORK_STATE_ERRORS:
        return None
    return errno, _TEMPORARY_WORK_STATE_ERRORS[errno]


def _api_message(data: dict[str, Any]) -> str:
    """Return the outer API message without serializing the response."""
    code = data.get("code", data.get("status"))
    return str(data.get("msg") or data.get("message") or f"API error code {code}")


def _is_auth_api_error(data: dict[str, Any]) -> bool:
    """Return true for authentication or permission failures."""
    code = _api_code(data)
    message = _api_message(data).lower()
    return code in (401, 403) or any(
        word in message
        for word in (
            "auth",
            "api key",
            "api-key",
            "access key",
            "permission",
            "forbidden",
            "unauthorized",
            "invalid ak",
        )
    )


def is_transient_api_error(data: dict[str, Any]) -> bool:
    """Classify temporary upstream errors reported inside a JSON body."""
    if _is_auth_api_error(data) or _api_code(data) == 0:
        return False

    message = _api_message(data).lower()
    if any(marker in message for marker in ("timeout", "timed out", "socket")):
        return True
    return _api_code(data) == -1 and any(
        status in message for status in ("502", "503", "504")
    )


def _parse_json_if_string(value: Any) -> Any:
    """Parse nested JSON strings, otherwise return the value unchanged."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped or stripped[0] not in "[{":
        return value
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return value


def parse_nested_json(value: Any) -> Any:
    """Return the value with every JSON string in it parsed."""
    value = _parse_json_if_string(value)
    if isinstance(value, dict):
        return {key: parse_nested_json(nested) for key, nested in value.items()}
    if isinstance(value, list):
        return [parse_nested_json(item) for item in value]
    return value


def extract_device_nickname(device: dict[str, Any]) -> str | None:
    """Extract the best available nickname from a device-list item."""
    for key in ("nickname", "nickName", "name", "deviceName", "botName"):
        value = device.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def extract_device_id(device: dict[str, Any], fallback: str) -> str:
    """Extract a stable-ish device identifier from a device-list item."""
    for key in ("did", "deviceId", "id", "serial", "sn", "name"):
        value = device.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return fallback


WORK_STATE_CODE_KEYS = ("cleanSt", "chargeSt", "stationSt")
WORK_STATE_PRIORITY_KEYS = (
    "data",
    "ctl",
    "body",
    "result",
    "response",
    "payload",
    "content",
    "value",
    "state",
    "workState",
    "work_state",
)


def extract_work_state(response: dict[str, Any]) -> dict[str, Any]:
    """Extract nested work-state data from known Open-API response variants."""
    found = _find_work_state_with_codes(response)
    if found:
        return found

    ret_only = _find_ret_only_state(response)
    if ret_only:
        return ret_only

    data = _parse_json_if_string(response.get("data"))
    return data if isinstance(data, dict) else {}


def _find_work_state_with_codes(value: Any, depth: int = 0) -> dict[str, Any]:
    """Recursively find a payload that contains cleanSt/chargeSt/stationSt."""
    if depth > 8:
        return {}
    value = _parse_json_if_string(value)

    if isinstance(value, dict):
        if any(key in value for key in WORK_STATE_CODE_KEYS):
            return value
        for key in WORK_STATE_PRIORITY_KEYS:
            if key in value:
                found = _find_work_state_with_codes(value[key], depth + 1)
                if found:
                    return found
        for nested in value.values():
            found = _find_work_state_with_codes(nested, depth + 1)
            if found:
                return found

    if isinstance(value, list):
        for item in value:
            found = _find_work_state_with_codes(item, depth + 1)
            if found:
                return found

    return {}


def _find_ret_only_state(value: Any, depth: int = 0) -> dict[str, Any]:
    """Find a `{ret: ...}` payload when Ecovacs omits the actual state codes."""
    if depth > 8:
        return {}
    value = _parse_json_if_string(value)

    if isinstance(value, dict):
        if "ret" in value:
            return value
        for key in WORK_STATE_PRIORITY_KEYS:
            if key in value:
                found = _find_ret_only_state(value[key], depth + 1)
                if found:
                    return found
        for nested in value.values():
            found = _find_ret_only_state(nested, depth + 1)
            if found:
                return found

    if isinstance(value, list):
        for item in value:
            found = _find_ret_only_state(item, depth + 1)
            if found:
                return found

    return {}


def _has_work_state_values(work_state: dict[str, Any]) -> bool:
    """Return true if a dictionary contains actual mower state code values."""
    return any(key in work_state for key in WORK_STATE_CODE_KEYS)


def _summarize_attempt(
    label: str, response: dict[str, Any], work_state: dict[str, Any]
) -> dict[str, Any]:
    """Create a compact, non-secret summary for diagnostics."""
    return {
        "variant": label,
        "code": response.get("code", response.get("status")),
        "data_type": type(response.get("data")).__name__,
        "data_shape": _response_data_shape(response),
        "work_state_keys": sorted(work_state.keys())[:20]
        if isinstance(work_state, dict)
        else [],
    }


def _response_data_shape(response: dict[str, Any]) -> list[str] | str:
    """Return a compact response-data shape without response values."""
    data = response.get("data")
    if isinstance(data, dict):
        return sorted(str(key) for key in data)[:20]
    if isinstance(data, list):
        return f"list[{len(data)}]"
    return type(data).__name__


_ERROR_KEY_WORDS = (
    "error",
    "err",
    "fault",
    "alarm",
    "warn",
    "warning",
    "abnormal",
    "exception",
    "stuck",
    "blocked",
    "block",
    "trap",
    "trapped",
    "help",
    "lift",
    "tilt",
)
_ERROR_VALUE_WORDS = (
    "error",
    "err",
    "fault",
    "alarm",
    "warn",
    "abnormal",
    "exception",
    "stuck",
    "blocked",
    "trapped",
    "help",
    "lifted",
    "tilt",
    "fail",
    "failed",
)
_OK_STRINGS = {
    "",
    "0",
    "0.0",
    "false",
    "none",
    "null",
    "normal",
    "ok",
    "success",
    "available",
    "[]",
    "{}",
    "no_error",
    "no error",
    "noerror",
}


def extract_error_info(
    response: dict[str, Any], work_state: dict[str, Any] | None = None
) -> ErrorInfo:
    """Best-effort problem detection for dashboard use.

    Ecovacs' public MCP docs do not currently document a dedicated GOAT error
    field. We therefore mark a problem only when the API itself reports a
    non-zero code/failed ret value or when the returned payload contains obvious
    error/fault/alarm/stuck style keys or values.
    """
    code = response.get("code", response.get("status", 0))
    try:
        if int(code) != 0:
            msg = str(
                response.get("msg") or response.get("message") or f"API-Code {code}"
            )
            return ErrorInfo(
                True, msg, {"source": "api_code", "code": code, "message": msg}
            )
    except TypeError, ValueError:
        pass

    state = work_state if isinstance(work_state, dict) else extract_work_state(response)
    ret = str(state.get("ret", response.get("ret", ""))).strip().lower()
    if ret and ret not in _OK_STRINGS:
        return ErrorInfo(True, f"Rückgabewert: {ret}", {"source": "ret", "ret": ret})

    clean = str(state.get("cleanSt", "")).strip().lower()
    charge = str(state.get("chargeSt", "")).strip().lower()
    station = str(state.get("stationSt", "")).strip().lower()
    for field, value in (
        ("cleanSt", clean),
        ("chargeSt", charge),
        ("stationSt", station),
    ):
        if _looks_like_error_value(value):
            return ErrorInfo(
                True, f"{field}: {value}", {"source": field, "value": value}
            )

    found = _find_error_marker(
        {
            key: value
            for key, value in response.items()
            if not key.startswith(_LOCAL_KEY_PREFIX)
        }
    )
    if found is not None:
        path, key, value = found
        return ErrorInfo(
            True,
            f"{key}: {_short_value(value)}",
            {
                "source": "payload_marker",
                "path": path,
                "key": key,
                "value": _short_value(value),
            },
        )

    return ErrorInfo(False, "OK", {})


def _find_error_marker(
    value: Any, path: str = "$", depth: int = 0
) -> tuple[str, str, Any] | None:
    """Find an obvious error-like field in a nested payload."""
    if depth > 8:
        return None
    value = _parse_json_if_string(value)

    if isinstance(value, dict):
        for key, nested in value.items():
            lowered_key = str(key).lower()
            if any(
                word in lowered_key for word in _ERROR_KEY_WORDS
            ) and _is_errorish_value(nested):
                return (path, str(key), nested)
        for key, nested in value.items():
            found = _find_error_marker(nested, f"{path}.{key}", depth + 1)
            if found is not None:
                return found

    if isinstance(value, list):
        for index, item in enumerate(value):
            found = _find_error_marker(item, f"{path}[{index}]", depth + 1)
            if found is not None:
                return found

    return None


def _is_errorish_value(value: Any) -> bool:
    """Return true if a field value represents a likely active problem."""
    value = _parse_json_if_string(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return value != 0
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _OK_STRINGS:
            return False
        return bool(lowered) and (
            any(word in lowered for word in _ERROR_VALUE_WORDS)
            or lowered not in _OK_STRINGS
        )
    if isinstance(value, dict):
        # A non-empty nested error object usually means an active/known problem,
        # unless it only contains obviously false/zero/OK values.
        return any(_is_errorish_value(nested) for nested in value.values())
    if isinstance(value, list):
        return any(_is_errorish_value(item) for item in value)
    return False


def _looks_like_error_value(value: str) -> bool:
    """Return true if a state code/string is obviously an error."""
    lowered = value.strip().lower()
    if lowered in _OK_STRINGS:
        return False
    return any(word in lowered for word in _ERROR_VALUE_WORDS)


def _short_value(value: Any, limit: int = 160) -> str:
    """Return a short, JSON-ish representation for a sensor state."""
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except TypeError:
        text = str(value)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}…"
