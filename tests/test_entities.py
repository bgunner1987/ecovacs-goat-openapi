"""States and commands of the entities."""

from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.ecovacs_goat_openapi.const import DOMAIN

from .conftest import OFFLINE, FakeCloud, add_entry, work_state

MOWER = "lawn_mower.goat"


async def _poll(hass, cloud, freezer, state):
    cloud.state = {"json": state}
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    return hass.states.get(MOWER).state


@pytest.mark.parametrize(
    ("clean", "charge", "expected"),
    [
        ("s", "i", "mowing"),
        ("R", "i", "mowing"),
        ("buildmap", "i", "mowing"),
        ("p", "i", "paused"),
        ("p", "sc", "paused"),
        ("p", "g", "returning"),
        ("h", "g", "returning"),
        ("h", "gp", "paused"),
        ("h", "sc", "docked"),
        ("h", "wc", "docked"),
        ("h", "i", "docked"),
        ("new", "i", "unknown"),
    ],
)
async def test_activity(
    hass: HomeAssistant, cloud: FakeCloud, clean, charge, expected
) -> None:
    """Every known combination of codes gives the right activity."""
    cloud.state = {"json": work_state(clean, charge)}
    await hass.config_entries.async_setup(add_entry(hass).entry_id)
    await hass.async_block_till_done()
    state = hass.states.get(MOWER)
    assert state.state == expected
    assert state.attributes["clean_state"] == clean
    assert state.attributes["charge_state"] == charge
    assert state.attributes["station_state"] == "i"
    assert state.attributes["nickname"] == "GOAT"
    assert state.attributes["api_host"] == "https://open.ecovacs.com"


async def test_idle_only_outside_of_the_station(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer
) -> None:
    """A full battery stays docked, a stop on the lawn is idle."""
    assert await _poll(hass, cloud, freezer, work_state("h", "i")) == "docked"
    assert await _poll(hass, cloud, freezer, work_state("s", "i")) == "mowing"
    assert await _poll(hass, cloud, freezer, work_state("h", "i")) == "idle"
    assert await _poll(hass, cloud, freezer, work_state("h", "g")) == "returning"
    assert await _poll(hass, cloud, freezer, work_state("h", "sc")) == "docked"
    assert await _poll(hass, cloud, freezer, work_state("h", "i")) == "docked"


async def test_sensors(hass: HomeAssistant, entry) -> None:
    """The state texts that automations use have not changed."""
    states = {s.entity_id: s.state for s in hass.states.async_all()}
    assert states == {
        MOWER: "docked",
        "binary_sensor.goat_error": "off",
        "sensor.goat_error_reason": "OK",
        "sensor.goat_mowing_state": "Inaktiv / beendet (h)",
        "sensor.goat_charging_state": "Lädt in Station (sc)",
        "sensor.goat_api_status": "ok",
    }
    raw = er.async_get(hass).async_get("sensor.goat_raw_work_state")
    assert raw.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_raw_sensor(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """The raw sensor is optional and clips its attributes."""
    entry = add_entry(hass)
    er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        "ecovacs_goat_openapi_GOAT_raw_work_state",
        suggested_object_id="raw",
        config_entry=entry,
        disabled_by=None,
    )
    cloud.state = {"json": work_state("s", "zz", big="x" * 4000)}
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    raw = hass.states.get("sensor.raw")
    assert raw.state == "available"
    assert raw.attributes["query_variant"] == "post_nickName"
    assert len(raw.attributes["work_state_json"]) == 3001
    assert hass.states.get("sensor.goat_charging_state").state == "zz"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({**work_state(), "code": 7, "msg": "x" * 300}, "x" * 255),
        (work_state(ret="fail"), "Rückgabewert: fail"),
        (work_state(clean="error"), "cleanSt: error"),
        (work_state(faults=[{"id": 3}]), 'faults: [{"id": 3}]'),
        (work_state(stuck=True), "stuck: true"),
    ],
)
async def test_problem(hass: HomeAssistant, cloud: FakeCloud, answer, reason) -> None:
    """Problems reported by Ecovacs set the problem sensor and the mower state."""
    cloud.state = {"json": answer}
    await hass.config_entries.async_setup(add_entry(hass).entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.goat_error").state == "on"
    assert hass.states.get(MOWER).state == "error"
    assert hass.states.get("sensor.goat_error_reason").state == reason
    assert hass.states.get("binary_sensor.goat_error").attributes["error_details"]


async def test_missing_code_is_reported(hass: HomeAssistant, cloud: FakeCloud) -> None:
    """A code Ecovacs did not send is shown as such."""
    cloud.state = {"json": {"code": 0, "data": {"cleanSt": "s", "lifted": 0}}}
    await hass.config_entries.async_setup(add_entry(hass).entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.goat_charging_state").state == "Nicht gemeldet"
    assert hass.states.get("binary_sensor.goat_error").state == "off"


@pytest.mark.parametrize(
    ("action", "state", "command"),
    [
        ("start_mowing", work_state("h", "sc"), ("GOAT", "Clean", "s")),
        ("start_mowing", work_state("p", "i"), ("GOAT", "Clean", "r")),
        ("pause", work_state("s", "i"), ("GOAT", "Clean", "p")),
        ("dock", work_state("s", "i"), ("GOAT", "Charge", "go-start")),
    ],
)
async def test_commands(
    hass: HomeAssistant, cloud: FakeCloud, action, state, command
) -> None:
    """The standard actions send the documented commands and refresh the state."""
    cloud.state = {"json": state}
    await hass.config_entries.async_setup(add_entry(hass).entry_id)
    await hass.async_block_till_done()
    polls = len(cloud.polls)
    await hass.services.async_call(
        "lawn_mower", action, {"entity_id": MOWER}, blocking=True
    )
    assert cloud.commands == [command]
    assert len(cloud.polls) > polls


@pytest.mark.parametrize("action", ["start_mowing", "pause", "dock"])
@pytest.mark.parametrize(
    ("answer", "key"),
    [
        ({"json": OFFLINE}, "command_offline"),
        ({"json": {**OFFLINE, "data": '{"ret":"fail","errno":"4200"}'}}, "command_offline"),
        ({"json": {"code": 0, "data": {"ret": "fail", "errno": 10004}}}, "command_unconfirmed"),
        ({"json": {"code": 0, "data": {"ret": "fail", "errno": 1}}}, "rejected"),
        ({"json": {"code": 0, "data": {"ret": False}}}, "rejected"),
        ({"json": {"code": 0, "data": {"errno": 500}}}, "rejected"),
        ({"json": {"code": 5, "msg": "no"}}, "rejected"),
        ({"json": {"status": "failure", "msg": "no"}}, "rejected"),
        ({"json": {"code": -1, "msg": "socket timed out"}}, "command_unconfirmed"),
        ({"json": {"msg": "hello"}}, "command_unconfirmed"),
        ({"json": []}, "rejected"),
        ({"text": "<html>"}, "rejected"),
        ({"status": 500}, "rejected"),
        ({"status": 502}, "command_unconfirmed"),
        ({"exc": TimeoutError()}, "command_unconfirmed"),
        ({"status": 401}, "command_invalid_auth"),
        ({"json": {"code": 0, "msg": "permission denied"}}, "command_invalid_auth"),
    ],
)  # fmt: skip
async def test_failed_command_raises(
    hass: HomeAssistant, entry, cloud: FakeCloud, action, answer, key
) -> None:
    """No failure of a command may look like a success."""
    if key == "rejected":
        key = {
            "start_mowing": "start_rejected",
            "pause": "pause_rejected",
            "dock": "return_rejected",
        }[action]
    cloud.command = answer
    with pytest.raises(HomeAssistantError) as error:
        await hass.services.async_call(
            "lawn_mower", action, {"entity_id": MOWER}, blocking=True
        )
    assert error.value.translation_key == key
    assert "GOAT" in str(error.value)
    # Only the way home is repeated, because that is always safe
    repeated = action == "dock" and ("exc" in answer or answer.get("status") == 502)
    assert len(cloud.commands) == (2 if repeated else 1)
    assert hass.states.get(MOWER).state == "docked"


@pytest.mark.parametrize(
    "answer",
    [
        {"code": 0},
        {"code": "0", "data": {"ret": "ok"}},
        {"status": "success"},
        {"data": {"ctl": {"data": {"ret": "ok", "errno": 0}}}},
    ],
)
async def test_confirmed_command(
    hass: HomeAssistant, entry, cloud: FakeCloud, answer
) -> None:
    """Every known form of a confirmation is accepted."""
    cloud.command = {"json": answer}
    await hass.services.async_call(
        "lawn_mower", "start_mowing", {"entity_id": MOWER}, blocking=True
    )
    # The cloud still reports the old state, the confirmed command wins
    assert hass.states.get(MOWER).state == "mowing"


async def test_start_override_ends(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer
) -> None:
    """The assumed state ends after 90 seconds, even while Ecovacs is offline."""
    call = {"target": {"entity_id": MOWER}, "blocking": True}
    await hass.services.async_call("lawn_mower", "start_mowing", **call)
    assert await _poll(hass, cloud, freezer, OFFLINE) == "mowing"
    assert await _poll(hass, cloud, freezer, OFFLINE) == "docked"


@pytest.mark.parametrize(
    ("action", "after", "expected"),
    [
        ("dock", work_state("h", "g"), "returning"),
        ("pause", work_state("p", "i"), "paused"),
    ],
)
async def test_next_command_ends_override(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer, action, after, expected
) -> None:
    """A mower that was just started is not shown as mowing after dock or pause."""
    call = {"target": {"entity_id": MOWER}, "blocking": True}
    await hass.services.async_call("lawn_mower", "start_mowing", **call)
    await hass.services.async_call("lawn_mower", action, **call)
    assert await _poll(hass, cloud, freezer, after) == expected


async def test_confirmed_state_ends_override(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer
) -> None:
    """Once Ecovacs reports mowing, its reports count again."""
    call = {"target": {"entity_id": MOWER}, "blocking": True}
    await hass.services.async_call("lawn_mower", "start_mowing", **call)
    assert await _poll(hass, cloud, freezer, work_state("s", "i")) == "mowing"
    assert entry.runtime_data.local_activity_override is None
