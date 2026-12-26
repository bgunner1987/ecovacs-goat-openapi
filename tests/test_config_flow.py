"""Every config flow, with every error and the recovery from it."""

import logging
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest

from custom_components.ecovacs_goat_openapi.const import DOMAIN

from .conftest import API_KEY, HOST, FakeCloud, add_entry

NEW_KEY = "new-key"
ONE = {"json": {"code": 0, "data": ["GOAT"]}}
TWO = {"json": {"code": 0, "data": [{"nickName": "GOAT", "did": "1"}, "Second"]}}
ERRORS = [
    ({"status": 401}, {"api_key": "invalid_auth"}),
    ({"json": {"code": 1, "msg": "invalid ak"}}, {"api_key": "invalid_auth"}),
    ({"exc": TimeoutError()}, {"base": "cannot_connect"}),
    ({"status": 500}, {"base": "cannot_connect"}),
    ({"text": "<html>"}, {"base": "cannot_connect"}),
    ({"json": {"code": "error", "msg": "broken"}}, {"base": "cannot_connect"}),
    ({"exc": RuntimeError()}, {"base": "unknown"}),
    ({"json": {"code": 0, "data": []}}, {"base": "no_devices"}),
    ({"json": {"code": 0, "data": None}}, {"base": "no_devices"}),
    ({"json": {"code": 0, "data": [{"did": "1"}, "", 5]}}, {"base": "no_devices"}),
]


def _devices(cloud: FakeCloud, answer) -> None:
    cloud.devices = answer
    cloud.apply()


async def _start(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert "scan_interval" not in {str(key) for key in result["data_schema"].schema}
    return result


async def _submit(hass: HomeAssistant, result, data):
    result = await hass.config_entries.flow.async_configure(result["flow_id"], data)
    await hass.async_block_till_done()
    return result


async def test_user_flow(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """One mower in the account is set up right away."""
    result = await _submit(
        hass,
        await _start(hass),
        {"api_key": API_KEY, "base_url": "open.ecovacs.com/portal/"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "GOAT"
    assert result["data"] == {"api_key": API_KEY, "base_url": HOST, "nickname": "GOAT"}
    assert result["result"].unique_id == "GOAT"
    assert result["result"].state is ConfigEntryState.LOADED


@pytest.mark.parametrize(("answer", "errors"), ERRORS)
async def test_user_flow_errors(
    hass: HomeAssistant, cloud: FakeCloud, answer, errors
) -> None:
    """Every error is shown and the same flow can be finished afterwards."""
    _devices(cloud, answer)
    result = await _submit(hass, await _start(hass), {"api_key": API_KEY})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    _devices(cloud, ONE)
    result = await _submit(hass, result, {"api_key": API_KEY})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "GOAT"


@pytest.mark.parametrize("host", ["https://", "https://[broken", "host:port"])
async def test_user_flow_invalid_host(
    hass: HomeAssistant, cloud: FakeCloud, host
) -> None:
    """A mistyped host is an error on its field."""
    result = await _submit(
        hass, await _start(hass), {"api_key": API_KEY, "base_url": host}
    )
    assert result["errors"] == {"base_url": "invalid_host"}
    result = await _submit(hass, result, {"api_key": API_KEY, "base_url": HOST})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_api_key_is_not_logged(
    hass: HomeAssistant, cloud: FakeCloud, caplog
) -> None:
    """The URL in an aiohttp error contains the key."""
    caplog.set_level(logging.DEBUG, logger="custom_components")
    _devices(cloud, {"status": 500})
    result = await _submit(hass, await _start(hass), {"api_key": API_KEY})
    assert result["errors"] == {"base": "cannot_connect"}
    assert "HTTP error 500" in caplog.text
    assert "ClientResponseError" not in caplog.text
    assert API_KEY not in "".join(
        r.getMessage() + str(r.exc_text) for r in caplog.records if DOMAIN in r.name
    )


async def test_select_device(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """With several mowers the user picks one."""
    _devices(cloud, TWO)
    result = await _submit(hass, await _start(hass), {"api_key": API_KEY})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_device"
    (selector,) = result["data_schema"].schema.values()
    assert selector.config["options"] == [
        {"value": "GOAT", "label": "GOAT (1)"},
        {"value": "Second", "label": "Second (Second)"},
    ]
    result = await _submit(hass, result, {"nickname": "Second"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "Second"
    assert result["data"]["nickname"] == "Second"


@pytest.mark.parametrize("answer", [ONE, TWO])
async def test_already_configured(
    hass: HomeAssistant, entry, cloud: FakeCloud, answer
) -> None:
    """The same mower cannot be added twice."""
    _devices(cloud, answer)
    result = await _submit(hass, await _start(hass), {"api_key": API_KEY})
    if result["type"] is FlowResultType.FORM:
        result = await _submit(hass, result, {"nickname": "GOAT"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_already_configured_after_rename(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    """A renamed mower is also recognized by its new name."""
    entry = add_entry(hass, "Old name")
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "nickname": "GOAT", "registry_name": "Old name"}
    )
    result = await _submit(hass, await _start(hass), {"api_key": API_KEY})
    assert result["reason"] == "already_configured"


async def test_reauth(hass: HomeAssistant, entry, cloud: FakeCloud) -> None:
    """A new key replaces the old one, everything else is kept."""
    old_data = dict(entry.data)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["nickname"] == "GOAT"
    result = await _submit(hass, result, {"api_key": NEW_KEY})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {**old_data, "api_key": NEW_KEY}
    assert entry.state is ConfigEntryState.LOADED
    assert NEW_KEY in cloud.keys


@pytest.mark.parametrize(
    ("answer", "errors"),
    [
        *ERRORS,
        ({"json": {"code": 0, "data": ["Other"]}}, {"api_key": "wrong_account"}),
    ],
)
async def test_reauth_errors(
    hass: HomeAssistant, entry, cloud: FakeCloud, answer, errors
) -> None:
    """A wrong key is not stored and the flow can be finished afterwards."""
    result = await entry.start_reauth_flow(hass)
    _devices(cloud, answer)
    result = await _submit(hass, result, {"api_key": NEW_KEY})
    assert result["errors"] == errors
    assert entry.data["api_key"] == API_KEY

    _devices(cloud, ONE)
    result = await _submit(hass, result, {"api_key": NEW_KEY})
    assert result["reason"] == "reauth_successful"
    assert entry.data["api_key"] == NEW_KEY


async def test_reconfigure(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """Key and host can change, a stored interval is kept."""
    entry = add_entry(hass, options={"scan_interval": 30})
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert "scan_interval" not in {str(key) for key in result["data_schema"].schema}
    result = await _submit(
        hass, result, {"api_key": NEW_KEY, "base_url": HOST, "nickname": "GOAT"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {
        "api_key": NEW_KEY,
        "base_url": HOST,
        "scan_interval": 60,
        "nickname": "GOAT",
    }
    assert entry.options == {"scan_interval": 30}
    assert entry.runtime_data.update_interval.total_seconds() == 30


@pytest.mark.parametrize(
    ("answer", "errors"),
    [
        *ERRORS,
        ({"json": {"code": 0, "data": ["Other"]}}, {"nickname": "device_not_found"}),
    ],
)
async def test_reconfigure_errors(
    hass: HomeAssistant, entry, cloud: FakeCloud, answer, errors
) -> None:
    """Nothing is stored until the new values work."""
    data = {"api_key": NEW_KEY, "base_url": HOST, "nickname": "GOAT"}
    result = await entry.start_reconfigure_flow(hass)
    _devices(cloud, answer)
    result = await _submit(hass, result, data)
    assert result["errors"] == errors
    assert entry.data["api_key"] == API_KEY

    _devices(cloud, ONE)
    result = await _submit(hass, result, data)
    assert result["reason"] == "reconfigure_successful"


async def test_reconfigure_rename_twice(
    hass: HomeAssistant, entry, cloud: FakeCloud
) -> None:
    """Renaming in the app keeps the entities of the mower."""
    entities = set(hass.states.async_entity_ids())
    for name in ("Renamed", "Renamed again"):
        _devices(cloud, {"json": {"code": 0, "data": [name]}})
        result = await entry.start_reconfigure_flow(hass)
        cloud.polls.clear()
        result = await _submit(
            hass, result, {"api_key": API_KEY, "base_url": HOST, "nickname": name}
        )
        assert result["reason"] == "reconfigure_successful"
        assert entry.data["registry_name"] == "GOAT"
        assert set(hass.states.async_entity_ids()) == entities
        assert set(cloud.polls) == {name}


async def test_reconfigure_other_mower(
    hass: HomeAssistant, entry, cloud: FakeCloud
) -> None:
    """The entities of one mower must never control another one."""
    _devices(cloud, TWO)
    data = {"api_key": API_KEY, "base_url": HOST, "nickname": "Second"}
    result = await entry.start_reconfigure_flow(hass)
    result = await _submit(hass, result, data)
    assert result["errors"] == {"nickname": "wrong_device"}
    result = await _submit(hass, result, {**data, "nickname": "GOAT"})
    assert result["reason"] == "reconfigure_successful"

    add_entry(hass, "Second")
    result = await entry.start_reconfigure_flow(hass)
    result = await _submit(hass, result, data)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_flow_uses_key_from_pasted_url(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    """The key is taken out of a pasted URL."""
    with patch(
        "custom_components.ecovacs_goat_openapi.async_setup_entry", return_value=None
    ):
        await _submit(
            hass, await _start(hass), {"api_key": f"{HOST}/robot?ak={API_KEY}&x=1"}
        )
    assert cloud.mocker.mock_calls[-1][1].query["ak"] == API_KEY
