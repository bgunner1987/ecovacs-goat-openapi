"""Fixtures for the tests that run in a real Home Assistant instance."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.ecovacs_goat_openapi.const import DOMAIN

HOST = "https://open.ecovacs.com"
CTL_URL = f"{HOST}/robot/ctl"
LIST_URL = f"{HOST}/robot/deviceList"
API_KEY = "test-key"


def work_state(clean: str = "h", charge: str = "sc", **extra: Any) -> dict[str, Any]:
    """Return an answer to GetWorkState."""
    state = {"ret": "ok", "cleanSt": clean, "chargeSt": charge, "stationSt": "i"}
    return {"code": 0, "msg": "OK", "data": {"ctl": {"data": {**state, **extra}}}}


OFFLINE = {"code": 0, "msg": "OK", "data": {"ret": "fail", "errno": 4200}}


class FakeCloud:
    """The Ecovacs cloud: answers per command and keeps what it was asked."""

    def __init__(self, mocker: AiohttpClientMocker) -> None:
        self.mocker = mocker
        self.state: dict[str, Any] = {"json": work_state()}
        self.command: dict[str, Any] = {"json": {"code": 0, "msg": "OK"}}
        self.devices: dict[str, Any] = {"json": {"code": 0, "data": ["GOAT"]}}
        self.commands: list[tuple[str, str, str]] = []
        self.polls: list[str] = []
        self.keys: set[str] = set()
        self.apply()

    def apply(self) -> None:
        """Register the current answers."""
        self.mocker.clear_requests()
        self.mocker.post(CTL_URL, side_effect=self._async_ctl)
        self.mocker.get(CTL_URL, side_effect=self._async_ctl)
        self.mocker.get(LIST_URL, **self.devices)

    async def _async_ctl(self, method: str, url: Any, data: Any) -> Any:
        data = data or url.query
        nickname = data.get("nickName") or data.get("nickname")
        self.keys.add(data["ak"])
        if data["cmd"] == "GetWorkState":
            self.polls.append(nickname)
            answer = self.state
        else:
            self.commands.append((nickname, data["cmd"], data["act"]))
            answer = self.command
        if callable(answer):
            answer = answer(nickname)
        if "exc" in answer:
            raise answer["exc"]
        return AiohttpClientMockResponse(method, url, **answer)


@pytest.fixture
def cloud(
    enable_custom_integrations: None,
    aioclient_mock: AiohttpClientMocker,
    monkeypatch: pytest.MonkeyPatch,
) -> FakeCloud:
    """Return the fake Ecovacs cloud."""
    # The pause between two attempts would never end with a frozen clock
    monkeypatch.setattr(
        "custom_components.ecovacs_goat_openapi.api.asyncio",
        SimpleNamespace(sleep=AsyncMock()),
    )
    return FakeCloud(aioclient_mock)


def add_entry(
    hass: HomeAssistant, nickname: str = "GOAT", **kwargs: Any
) -> MockConfigEntry:
    """Add a config entry as version 0.3.1 stored it."""
    data = {
        "api_key": API_KEY,
        "base_url": HOST,
        "scan_interval": 60,
        "nickname": nickname,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=nickname,
        unique_id=nickname,
        version=1,
        minor_version=6,
        data={**data, **kwargs.pop("data", {})},
        **kwargs,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def entry(hass: HomeAssistant, cloud: FakeCloud) -> MockConfigEntry:
    """Return a loaded config entry."""
    entry = add_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
