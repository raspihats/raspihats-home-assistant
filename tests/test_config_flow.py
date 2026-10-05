"""The config and options flows."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from raspihats.i2c_hats import I2CHat

from custom_components.raspihats.const import DOMAIN

from .conftest import SetupBoard
from .fake_bus import FakeBoard, FakeBus


@pytest.fixture
def no_setup() -> Generator[None]:
    """Create entries without setting them up."""
    with patch("custom_components.raspihats.async_setup_entry", return_value=True):
        yield


async def _pick(hass: HomeAssistant, model: str, address: str) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"board": model}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "address"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"address": address}
    )


@pytest.mark.usefixtures("no_setup")
async def test_add_board(hass: HomeAssistant, bus: FakeBus) -> None:
    bus.add(0x53, FakeBoard("DQ10rly"))
    result = await _pick(hass, "DQ10rly", "0x53")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "DQ10rly 0x53"
    assert result["data"] == {"board": "DQ10rly", "address": 0x53}
    assert result["result"].unique_id == "0x53"


async def test_address_choices_follow_the_model(
    hass: HomeAssistant, bus: FakeBus
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"board": "DI16ac"}
    )
    selector = result["data_schema"].schema["address"]
    assert selector.config["options"][0] == "0x40"
    assert selector.config["options"][-1] == "0x4F"


@pytest.mark.usefixtures("no_setup")
async def test_wrong_board(hass: HomeAssistant, bus: FakeBus) -> None:
    bus.add(0x50, FakeBoard("DQ5rly"))
    result = await _pick(hass, "DQ10rly", "0x50")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "wrong_board"}
    assert result["description_placeholders"]["found"] == "DQ5rly I2C-HAT"

    # The user corrects the address without starting over.
    bus.add(0x51, FakeBoard("DQ10rly"))
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"address": "0x51"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_nothing_at_the_address(hass: HomeAssistant, bus: FakeBus) -> None:
    result = await _pick(hass, "DQ10rly", "0x50")
    assert result["errors"] == {"base": "no_response"}


async def test_i2c_not_enabled(hass: HomeAssistant) -> None:
    previous = I2CHat._i2c_bus
    I2CHat._i2c_bus = None
    try:
        with patch(
            "raspihats.i2c_hats._base.smbus2.SMBus",
            side_effect=FileNotFoundError(2, "No such file or directory"),
        ):
            result = await _pick(hass, "DQ10rly", "0x50")
    finally:
        I2CHat._i2c_bus = previous
    assert result["errors"] == {"base": "bus_unavailable"}


async def test_already_configured(hass: HomeAssistant, setup_board: SetupBoard) -> None:
    await setup_board("DQ10rly", address=0x50)
    result = await _pick(hass, "DQ10rly", "0x50")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def _add_input_board(hass: HomeAssistant, model: str, address: str) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"board": model}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"address": address}
    )


@pytest.mark.usefixtures("no_setup")
async def test_input_board_starts_on_the_factory_interrupt_line(
    hass: HomeAssistant, bus: FakeBus
) -> None:
    bus.add(0x40, FakeBoard("DI16ac"))
    result = await _add_input_board(hass, "DI16ac", "0x40")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].options == {"irq_gpio": "gpio21"}


@pytest.mark.usefixtures("no_setup")
async def test_2x_input_board_too(hass: HomeAssistant, bus: FakeBus) -> None:
    bus.add(0x40, FakeBoard("DI16ac", firmware=(2, 1, 2), irq_enable=False))
    result = await _add_input_board(hass, "DI16ac", "0x40")
    assert result["result"].options == {"irq_gpio": "gpio21"}


@pytest.mark.usefixtures("no_setup")
async def test_no_capture_queue_is_polled(hass: HomeAssistant, bus: FakeBus) -> None:
    bus.add(0x40, FakeBoard("DI16ac", firmware=(2, 0, 1), irq=False))
    result = await _add_input_board(hass, "DI16ac", "0x40")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].options == {}
