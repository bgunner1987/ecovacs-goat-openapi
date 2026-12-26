"""Setup, polling and unloading in a real Home Assistant instance."""

from datetime import timedelta
import logging

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.ecovacs_goat_openapi.const import DOMAIN

from .conftest import API_KEY, OFFLINE, FakeCloud, add_entry, work_state

MOWER = "lawn_mower.goat"
UNIQUE_IDS = {
    "ecovacs_goat_openapi_GOAT_mower",
    "ecovacs_goat_openapi_GOAT_error",
    "ecovacs_goat_openapi_GOAT_error_reason",
    "ecovacs_goat_openapi_GOAT_mowing_state",
    "ecovacs_goat_openapi_GOAT_charging_state",
    "ecovacs_goat_openapi_GOAT_api_status",
    "ecovacs_goat_openapi_GOAT_raw_work_state",
}


async def _poll(hass, freezer, seconds=61):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_setup_keeps_identifiers_and_unload(
    hass: HomeAssistant, entry, cloud: FakeCloud
) -> None:
    """Existing installations keep their unique IDs and device identifier."""
    assert entry.state is ConfigEntryState.LOADED
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert {entity.unique_id for entity in entities} == UNIQUE_IDS
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.identifiers == {(DOMAIN, "GOAT")}
    assert (device.name, device.manufacturer) == ("GOAT", "Ecovacs")
    assert cloud.keys == {API_KEY}

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get(MOWER).state == "unavailable"
    # Automations stay valid while the entry is not loaded
    assert hass.services.has_service(DOMAIN, "pause_mowing")


async def test_existing_entity_id_survives(hass: HomeAssistant, cloud) -> None:
    """A registry entry of an older version is reused with its own entity ID."""
    entry = add_entry(hass)
    er.async_get(hass).async_get_or_create(
        "lawn_mower",
        DOMAIN,
        "ecovacs_goat_openapi_GOAT_mower",
        suggested_object_id="my_mower",
        config_entry=entry,
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("lawn_mower.my_mower").state == "docked"
    assert hass.states.get(MOWER) is None


async def test_registry_name_after_rename(hass: HomeAssistant, cloud) -> None:
    """A renamed mower keeps its entities, but is addressed by its new name."""
    entry = add_entry(hass, "New name", data={"registry_name": "GOAT"})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert {entity.unique_id for entity in entities} == UNIQUE_IDS
    assert set(cloud.polls) == {"New name"}


@pytest.mark.parametrize(
    ("data", "options", "seconds"),
    [
        ({}, {}, 60),
        ({"scan_interval": 120}, {}, 120),
        ({"scan_interval": 120}, {"scan_interval": 30}, 30),
        ({"scan_interval": 1}, {}, 15),
    ],
)
async def test_stored_interval_is_honoured(
    hass: HomeAssistant, cloud, data, options, seconds
) -> None:
    """The interval left the UI, but a stored value still counts."""
    entry = add_entry(hass, data=data, options=options)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.runtime_data.update_interval == timedelta(seconds=seconds)


@pytest.mark.parametrize(
    "answer",
    [
        {"exc": TimeoutError()},
        {"status": 500},
        {"json": OFFLINE},
        {"json": {"code": 0, "data": {"unexpected": True}}},
    ],
)
async def test_setup_is_retried(hass: HomeAssistant, cloud: FakeCloud, answer) -> None:
    """Every temporary problem leads to a retry and not to an error."""
    cloud.state = answer
    entry = add_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    "answer", [{"status": 401}, {"json": {"code": 1, "msg": "invalid ak"}}]
)
async def test_rejected_key_starts_reauth(
    hass: HomeAssistant, cloud: FakeCloud, answer
) -> None:
    """A rejected key asks the user for a new one."""
    cloud.state = answer
    entry = add_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["step_id"] == "reauth_confirm"


async def test_rejected_key_while_running(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer
) -> None:
    """A key that expires later makes the entities unavailable and starts reauth."""
    cloud.state = {"status": 403}
    await _poll(hass, freezer)
    assert hass.states.get(MOWER).state == "unavailable"
    assert len(hass.config_entries.flow.async_progress()) == 1


@pytest.mark.parametrize(
    "answer",
    [
        {"exc": TimeoutError()},
        {"json": OFFLINE},
        {"json": {"code": -1, "msg": "timeout"}},
        {"json": {"code": 0, "data": {"unexpected": True}}},
    ],
)
async def test_outage_keeps_state_for_ten_minutes(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer, caplog, answer
) -> None:
    """Short outages are bridged, long ones make the entities unavailable."""
    caplog.set_level(logging.INFO)
    good = cloud.state
    cloud.state = answer
    for _ in range(10):
        await _poll(hass, freezer)
        assert hass.states.get(MOWER).state == "docked"
    await _poll(hass, freezer)
    assert hass.states.get(MOWER).state == "unavailable"
    assert hass.states.get("sensor.goat_mowing_state").state == "unavailable"

    # Neither the outage nor the schema warning is repeated on every poll
    caplog.clear()
    for _ in range(3):
        await _poll(hass, freezer)
        assert hass.states.get(MOWER).state == "unavailable"
    assert not [r for r in caplog.records if DOMAIN in r.name]

    cloud.state = good
    await _poll(hass, freezer)
    assert hass.states.get(MOWER).state == "docked"
    assert len([r for r in caplog.records if DOMAIN in r.name]) == 1


@pytest.mark.parametrize("seconds", [240, 420, 3600])
async def test_outage_with_long_stored_interval(
    hass: HomeAssistant, cloud: FakeCloud, freezer, seconds
) -> None:
    """The 10 minutes also count if the entry polls less often."""
    entry = add_entry(hass, options={"scan_interval": seconds})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    good = cloud.state
    cloud.state = {"json": OFFLINE}
    await _poll(hass, freezer, seconds + 1)
    assert hass.states.get(MOWER).state == "docked"
    for _ in range(9):
        await _poll(hass, freezer)
    assert hass.states.get(MOWER).state == "docked"
    await _poll(hass, freezer, 60)
    assert hass.states.get(MOWER).state == "unavailable"

    # After that, the stored interval counts again
    cloud.polls.clear()
    await _poll(hass, freezer, seconds - 2)
    assert cloud.polls == []
    cloud.state = good
    await _poll(hass, freezer, 3)
    assert hass.states.get(MOWER).state == "docked"
    assert entry.runtime_data.update_interval == timedelta(seconds=seconds)


async def test_schema_warning_is_logged_once(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer, caplog
) -> None:
    """An answer without state codes warns once per episode."""
    cloud.state = {"json": {"code": 0, "data": {"unexpected": True}}}
    for _ in range(4):
        await _poll(hass, freezer)
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert sum("did not contain cleanSt" in r.getMessage() for r in warnings) == 1


async def test_old_state_does_not_return(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer
) -> None:
    """Unavailable entities do not come back with old data."""
    cloud.state = {"status": 500}
    await _poll(hass, freezer)
    assert hass.states.get(MOWER).state == "unavailable"
    cloud.state = {"json": OFFLINE}
    await _poll(hass, freezer)
    assert hass.states.get(MOWER).state == "unavailable"


async def test_offline_mower_is_asked_once_per_poll(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer
) -> None:
    """The fallback requests are not wasted on a mower that is offline."""
    cloud.polls.clear()
    cloud.state = {"json": OFFLINE}
    await _poll(hass, freezer)
    assert len(cloud.polls) == 1


async def test_retried_poll_is_no_mower_problem(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer
) -> None:
    """A network error that the retry fixed must not raise the problem sensor."""
    answers = iter([{"exc": TimeoutError()}, {"json": work_state()}])
    cloud.state = lambda _: next(answers)
    await _poll(hass, freezer)
    assert hass.states.get("binary_sensor.goat_error").state == "off"
    assert hass.states.get(MOWER).state == "docked"
