"""The board settings: one page, in General, Inputs and Outputs sections."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import SetupBoard, sections, settings_form
from .fake_bus import FakeLine

IRQ = {"irq_gpio": "gpio21"}


async def _save(hass: HomeAssistant, result: dict, values: dict) -> dict:
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], values
    )
    await hass.async_block_till_done()
    return result


def _readings(result: dict) -> list[str]:
    for part in result["data_schema"].schema.values():
        for key, field in part.schema.schema.items():
            if str(key) == "input_reading":
                return field.config["options"]
    return []


async def test_relay_board_starts_from_the_board(
    hass: HomeAssistant, setup_board: SetupBoard
) -> None:
    entry, board = await setup_board("DQ5rly")
    board.cwdt_ms = 5000
    board.safety_value = 0b00010
    board.safety_mask = 0b11011
    board.power_on_value = 0b00001

    result = await settings_form(hass, entry)
    assert result["step_id"] == "init"
    form = sections(result)
    assert form == {
        "general": {"watchdog_timeout": 5.0},
        "outputs": {"safe_on": ["Q1"], "safe_hold": ["Q2"], "power_on": ["Q0"]},
    }

    # Saving what was shown leaves the board's EEPROM alone.
    board.writes.clear()
    result = await _save(hass, result, form)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert board.writes == []
    assert entry.options == {
        "watchdog_timeout": 5.0,
        "safe_on": ["Q1"],
        "safe_hold": ["Q2"],
        "power_on": ["Q0"],
    }
    assert entry.runtime_data.poll_interval.total_seconds() == 0.5


async def test_one_page_for_an_input_board(
    hass: HomeAssistant, setup_board: SetupBoard, gpio: list[FakeLine]
) -> None:
    entry, _ = await setup_board("DI6acDQ6rly", options=IRQ)
    result = await settings_form(hass, entry)
    assert result["step_id"] == "init"
    form = sections(result)
    assert list(form) == ["general", "inputs", "outputs"]
    assert form["inputs"] == {"input_reading": "gpio21", "inverted_inputs": []}
    assert _readings(result) == [
        "gpio21",
        "gpio20",
        "gpio22",
        "gpio23",
        "poll_50",
        "poll_100",
        "poll_250",
        "poll_500",
        "poll_1000",
    ]

    result = await _save(hass, result, form)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["irq_gpio"] == "gpio21"
    assert "poll_interval" not in entry.options
    assert "input_reading" not in entry.options
    assert entry.runtime_data.poll_interval.total_seconds() == 0.5


async def test_choosing_polling(hass: HomeAssistant, setup_board: SetupBoard) -> None:
    entry, board = await setup_board("DI6acDQ6rly", options=IRQ)
    result = await settings_form(hass, entry)
    form = sections(result)
    form["inputs"]["input_reading"] = "poll_100"
    result = await _save(hass, result, form)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["irq_gpio"] == "off"
    assert entry.options["poll_interval"] == 100
    assert entry.runtime_data.poll_interval.total_seconds() == 0.1
    assert not board.armed

    # And back: the form shows the polling choice it was left on.
    result = await settings_form(hass, entry)
    assert sections(result)["inputs"]["input_reading"] == "poll_100"


async def test_input_board_without_capture_queue(
    hass: HomeAssistant, setup_board: SetupBoard
) -> None:
    entry, _ = await setup_board("DI16ac", firmware=(2, 0, 1), irq=False)
    result = await settings_form(hass, entry)
    assert sections(result) == {
        "general": {"watchdog_timeout": 0.0},
        "inputs": {"input_reading": "poll_250", "inverted_inputs": []},
    }
    assert _readings(result) == [
        "poll_50",
        "poll_100",
        "poll_250",
        "poll_500",
        "poll_1000",
    ]


async def test_options_follow_the_firmware(
    hass: HomeAssistant, setup_board: SetupBoard
) -> None:
    entry, _ = await setup_board(
        "DI6acDQ6rly",
        firmware=(2, 2, 0),
        safety_mask=False,
        polarity=False,
        irq_enable=False,
    )
    result = await settings_form(hass, entry)
    assert sections(result) == {
        "general": {"watchdog_timeout": 0.0},
        "inputs": {"input_reading": "poll_250"},
        "outputs": {"safe_on": [], "power_on": []},
    }


async def test_saving_writes_only_what_changed(
    hass: HomeAssistant, setup_board: SetupBoard
) -> None:
    entry, board = await setup_board("DI6acDQ6rly")
    result = await settings_form(hass, entry)
    # Nothing ticked: the form leaves the lists out entirely.
    result = await _save(
        hass,
        result,
        {
            "general": {"watchdog_timeout": 10},
            "inputs": {"input_reading": "poll_500"},
            "outputs": {},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        "watchdog_timeout": 10,
        "poll_interval": 500,
        "irq_gpio": "off",
        "inverted_inputs": [],
        "safe_on": [],
        "safe_hold": [],
        "power_on": [],
    }
    assert board.writes == [("cwdt_ms", 10_000)]


async def test_watchdog_has_to_cover_a_few_polls(
    hass: HomeAssistant, setup_board: SetupBoard
) -> None:
    entry, _ = await setup_board("DI16ac", irq=False)
    result = await settings_form(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"general": {"watchdog_timeout": 3}, "inputs": {"input_reading": "poll_1000"}},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"general": "watchdog_too_short"}

    result = await _save(
        hass,
        result,
        {"general": {"watchdog_timeout": 4}, "inputs": {"input_reading": "poll_1000"}},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_watchdog_minimum_without_polling(
    hass: HomeAssistant, setup_board: SetupBoard
) -> None:
    entry, _ = await setup_board("DQ5rly")
    result = await settings_form(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"general": {"watchdog_timeout": 1.5}, "outputs": {}}
    )
    assert result["errors"] == {"general": "watchdog_too_short"}


async def test_watchdog_written_to_the_millisecond(
    hass: HomeAssistant, setup_board: SetupBoard
) -> None:
    entry, board = await setup_board("DQ5rly")
    result = await settings_form(hass, entry)
    # 12.345 * 1000 is 12344.99... in floating point.
    result = await _save(
        hass, result, {"general": {"watchdog_timeout": 12.345}, "outputs": {}}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert board.cwdt_ms == 12_345


async def test_settings_need_the_board_online(
    hass: HomeAssistant, setup_board: SetupBoard, poll
) -> None:
    entry, board = await setup_board("DQ5rly")
    board.responding = False
    await poll()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"


async def test_board_drops_off_while_reading(
    hass: HomeAssistant, setup_board: SetupBoard
) -> None:
    entry, board = await setup_board("DQ5rly")
    original = board.handle

    def drop(cmd, data):
        if cmd.name == "CWDT_GET_PERIOD":
            board.responding = False
        return original(cmd, data)

    board.handle = drop
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"
