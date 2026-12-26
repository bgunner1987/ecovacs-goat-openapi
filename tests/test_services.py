"""The actions of the integration and how they find the mower."""

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
import probatio
import pytest

from custom_components.ecovacs_goat_openapi.const import DOMAIN

from .conftest import OFFLINE, FakeCloud, add_entry, work_state

COMMANDS = {
    "start_mowing": ("Clean", "s"),
    "pause_mowing": ("Clean", "p"),
    "return_to_base": ("Charge", "go-start"),
}


async def _call(hass, name="pause_mowing", data=None, **kwargs):
    await hass.services.async_call(DOMAIN, name, data or {}, blocking=True, **kwargs)


def _device_id(hass, entry):
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


@pytest.fixture
async def second(hass: HomeAssistant, entry):
    """Return a second loaded entry."""
    second = add_entry(hass, "Second")
    await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    return second


@pytest.mark.parametrize("name", COMMANDS)
async def test_calls_of_old_automations(
    hass: HomeAssistant, entry, cloud: FakeCloud, name
) -> None:
    """Calls without a target, with an entry ID or a nickname work as before."""
    for data in (
        {},
        {"config_entry_id": entry.entry_id},
        {"nickname": "GOAT"},
        {"config_entry_id": "", "nickname": ""},
    ):
        cloud.commands.clear()
        await _call(hass, name, data)
        assert cloud.commands == [("GOAT", *COMMANDS[name])]


async def test_every_kind_of_target(
    hass: HomeAssistant, entry, second, cloud: FakeCloud
) -> None:
    """A target reaches exactly the mowers it contains."""
    area = ar.async_get(hass).async_create("Garden")
    dr.async_get(hass).async_update_device(_device_id(hass, second), area_id=area.id)
    for target, expected in (
        ({"device_id": _device_id(hass, entry)}, {"GOAT"}),
        ({"device_id": [_device_id(hass, second)]}, {"Second"}),
        ({"entity_id": "lawn_mower.goat"}, {"GOAT"}),
        ({"entity_id": ["lawn_mower.goat", "lawn_mower.second"]}, {"GOAT", "Second"}),
        ({"entity_id": "all"}, {"GOAT", "Second"}),
        ({"entity_id": "all", "exclude": {"entity_id": "lawn_mower.goat"}}, {"Second"}),
        ({"area_id": area.id}, {"Second"}),
    ):
        cloud.commands.clear()
        await _call(hass, target=target)
        assert {command[0] for command in cloud.commands} == expected
        assert len(cloud.commands) == len(expected)


async def test_hidden_mower_entity(
    hass: HomeAssistant, entry, cloud: FakeCloud
) -> None:
    """A device target also works if the mower entity is hidden."""
    er.async_get(hass).async_update_entity(
        "lawn_mower.goat", hidden_by=er.RegistryEntryHider.USER
    )
    await _call(hass, target={"device_id": _device_id(hass, entry)})
    assert cloud.commands == [("GOAT", "Clean", "p")]


@pytest.mark.parametrize(
    "data",
    [
        {"entity_id": "light.kitchen"},
        {"entity_id": "none"},
        {"entity_id": []},
        {"entity_id": "sensor.goat_error_reason"},
        {"device_id": "unknown"},
        {"area_id": "unknown"},
        {"exclude": {"entity_id": "light.kitchen"}},
    ],
)
async def test_target_without_mower(
    hass: HomeAssistant, entry, cloud: FakeCloud, data
) -> None:
    """A target without a mower never falls back to the only mower."""
    with pytest.raises(ServiceValidationError) as error:
        await _call(hass, "start_mowing", data)
    assert error.value.translation_key == "no_mower_targeted"
    assert cloud.commands == []


async def test_disabled_mower_entity(
    hass: HomeAssistant, entry, cloud: FakeCloud
) -> None:
    """A mower whose entity was disabled is not started, however it is targeted."""
    device_id = _device_id(hass, entry)
    er.async_get(hass).async_update_entity(
        "lawn_mower.goat", disabled_by=er.RegistryEntryDisabler.USER
    )
    for target in (
        {"entity_id": "lawn_mower.goat"},
        {"device_id": device_id},
        {"entity_id": "all"},
    ):
        with pytest.raises(ServiceValidationError) as error:
            await _call(hass, "start_mowing", target=target)
        assert error.value.translation_key == "no_mower_targeted"
    assert cloud.commands == []


async def test_leftovers_of_another_mower(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    """Up to version 0.3.1 an entry could be switched to another nickname.

    The device and the entities of the first nickname stayed registered. They must
    not start the mower the entry controls now, nor send a command twice.
    """
    entry = add_entry(hass)
    old_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "Old")}
    )
    er.async_get(hass).async_get_or_create(
        "lawn_mower",
        DOMAIN,
        "ecovacs_goat_openapi_Old_mower",
        suggested_object_id="old",
        config_entry=entry,
        device_id=old_device.id,
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for target in ({"entity_id": "lawn_mower.old"}, {"device_id": old_device.id}):
        with pytest.raises(ServiceValidationError) as error:
            await _call(hass, "start_mowing", target=target)
        assert error.value.translation_key == "no_mower_targeted"
    assert cloud.commands == []

    await _call(hass, "start_mowing", {"entity_id": "all"})
    assert cloud.commands == [("GOAT", "Clean", "s")]


async def test_typo_in_target_is_logged(
    hass: HomeAssistant, entry, cloud: FakeCloud, caplog
) -> None:
    """The other mowers still get the command."""
    await _call(hass, target={"entity_id": ["lawn_mower.goat", "lawn_mower.typo"]})
    assert cloud.commands == [("GOAT", "Clean", "p")]
    assert "entities lawn_mower.typo are missing" in caplog.text


async def test_two_mowers_need_a_choice(
    hass: HomeAssistant, entry, second, cloud: FakeCloud
) -> None:
    """Without a clear choice no mower gets a command."""
    for data in (
        {},
        {"nickname": "Unknown"},
        {"config_entry_id": "unknown"},
        {
            "config_entry_id": second.entry_id,
            "device_id": _device_id(hass, entry),
        },
    ):
        with pytest.raises(ServiceValidationError):
            await _call(hass, data=data)
    assert cloud.commands == []

    await _call(hass, data={"nickname": "Second"})
    await _call(hass, data={"nickname": "GOAT", "entity_id": "all"})
    await _call(hass, data={"config_entry_id": second.entry_id})
    assert [command[0] for command in cloud.commands] == ["Second", "GOAT", "Second"]


async def test_target_and_nickname_contradict(
    hass: HomeAssistant, entry, cloud: FakeCloud
) -> None:
    """A command never goes to a mower outside of the target."""
    target = {"entity_id": "lawn_mower.goat"}
    with pytest.raises(ServiceValidationError) as error:
        await _call(hass, "start_mowing", {"nickname": "Neighbour"}, target=target)
    assert error.value.translation_key == "nickname_not_found"
    assert cloud.commands == []

    await _call(hass, "start_mowing", {"nickname": "GOAT"}, target=target)
    assert cloud.commands == [("GOAT", "Clean", "s")]


async def test_foreign_nickname_does_not_change_own_state(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    """A command for another mower of the account says nothing about this one."""
    cloud.state = {"json": work_state("p", "i")}
    await hass.config_entries.async_setup(add_entry(hass).entry_id)
    await hass.async_block_till_done()
    for name in COMMANDS:
        await _call(hass, name, {"nickname": "Neighbour"})
    # It starts instead of resuming the paused task of the own mower
    assert cloud.commands == [("Neighbour", *command) for command in COMMANDS.values()]
    assert hass.states.get("lawn_mower.goat").state == "paused"


async def test_entry_not_loaded(hass: HomeAssistant, entry, cloud: FakeCloud) -> None:
    """The user learns that the entry is not loaded."""
    device_id = _device_id(hass, entry)
    await hass.config_entries.async_unload(entry.entry_id)
    for data in ({}, {"device_id": device_id}):
        with pytest.raises(ServiceValidationError) as error:
            await _call(hass, data=data)
        assert error.value.translation_key == "service_config_entry_not_loaded"


async def test_one_failure_does_not_stop_the_others(
    hass: HomeAssistant, entry, second, cloud: FakeCloud
) -> None:
    """All mowers get the command, the failure is still reported."""
    cloud.command = lambda nickname: {
        "json": OFFLINE if nickname == "GOAT" else {"code": 0}
    }
    with pytest.raises(HomeAssistantError) as error:
        await _call(hass, "return_to_base", {"entity_id": "all"})
    assert error.value.translation_key == "command_offline"
    assert [command[0] for command in cloud.commands] == ["GOAT", "Second"]


async def test_entry_not_loaded_does_not_stop_the_others(
    hass: HomeAssistant, entry, second, cloud: FakeCloud
) -> None:
    """The mowers that can be reached are paused, the failure is still reported."""
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError) as error:
        await _call(hass, target={"entity_id": "all"})
    assert error.value.translation_key == "service_config_entry_not_loaded"
    assert cloud.commands == [("Second", "Clean", "p")]


async def test_refresh(hass: HomeAssistant, entry, cloud: FakeCloud) -> None:
    """The refresh reads the state now and reports if that failed."""
    cloud.state = {"json": work_state("s", "i")}
    await _call(hass, "refresh", {"device_id": _device_id(hass, entry)})
    assert hass.states.get("lawn_mower.goat").state == "mowing"
    assert cloud.commands == []


@pytest.mark.parametrize("answer", [{"json": OFFLINE}, {"status": 500}])
async def test_failed_refresh(
    hass: HomeAssistant, entry, cloud: FakeCloud, answer
) -> None:
    """A refresh that only returns the old state is a failure."""
    cloud.state = answer
    with pytest.raises(HomeAssistantError) as error:
        await _call(hass, "refresh")
    assert error.value.translation_key == "refresh_failed"


async def test_refresh_has_no_nickname(hass: HomeAssistant, entry) -> None:
    """The field was never part of this action."""
    with pytest.raises(probatio.Invalid):
        await _call(hass, "refresh", {"nickname": "GOAT"})
