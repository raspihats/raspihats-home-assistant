"""Config and options flows for the Raspihats integration."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
import voluptuous as vol

from .board import (
    Board,
    BoardError,
    BoardIdentity,
    BoardSettings,
    BusUnavailable,
    WrongBoard,
    address_range,
    mask_to_labels,
)
from .const import (
    BACKGROUND_POLL_INTERVAL,
    CONF_BOARD,
    CONF_INPUT_READING,
    CONF_INVERTED_INPUTS,
    CONF_IRQ_GPIO,
    CONF_POLL_INTERVAL,
    CONF_POWER_ON,
    CONF_SAFE_HOLD,
    CONF_SAFE_ON,
    CONF_WATCHDOG_TIMEOUT,
    DEFAULT_IRQ_GPIO,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    IRQ_GPIOS,
    IRQ_OFF,
    MAX_WATCHDOG_TIMEOUT,
    MIN_WATCHDOG_TIMEOUT,
    POLL_INTERVALS,
    POLL_PREFIX,
    SECTION_GENERAL,
    SECTION_INPUTS,
    SECTION_OUTPUTS,
    SUPPORTED_BOARDS,
    WATCHDOG_POLLS,
)
from .coordinator import RaspihatsConfigEntry


class RaspihatsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add one board: its model, then its address."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._model = SUPPORTED_BOARDS[0]

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: RaspihatsConfigEntry,
    ) -> RaspihatsOptionsFlow:
        """Return the options flow."""
        return RaspihatsOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the board model."""
        if user_input is not None:
            self._model = user_input[CONF_BOARD]
            return await self.async_step_address()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_BOARD): SelectSelector(
                        SelectSelectorConfig(
                            options=list(SUPPORTED_BOARDS),
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_address(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the address and check the board answers there."""
        addresses = [f"0x{address:02X}" for address in address_range(self._model)]
        errors: dict[str, str] = {}
        placeholders = {"board": self._model, "default": addresses[0], "found": ""}

        if user_input is not None:
            address = int(user_input[CONF_ADDRESS], 16)
            await self.async_set_unique_id(f"0x{address:02x}")
            self._abort_if_unique_id_configured()
            board = Board(address, self._model)
            try:
                identity = await self.hass.async_add_executor_job(board.open)
            except BusUnavailable:
                errors["base"] = "bus_unavailable"
            except WrongBoard as err:
                errors["base"] = "wrong_board"
                placeholders["found"] = err.found
            except BoardError:
                errors["base"] = "no_response"
            else:
                # Input boards start on the factory interrupt jumper setting;
                # Configure changes it.
                return self.async_create_entry(
                    title=f"{self._model} 0x{address:02X}",
                    data={CONF_BOARD: self._model, CONF_ADDRESS: address},
                    options=(
                        {CONF_IRQ_GPIO: DEFAULT_IRQ_GPIO} if identity.has_irq else {}
                    ),
                )

        return self.async_show_form(
            step_id="address",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_ADDRESS): SelectSelector(
                            SelectSelectorConfig(
                                options=addresses,
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        )
                    }
                ),
                user_input or {CONF_ADDRESS: addresses[0]},
            ),
            errors=errors,
            description_placeholders=placeholders,
        )


class RaspihatsOptionsFlow(OptionsFlowWithReload):
    """The board's settings, on one page, most of them stored on the board."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the settings in sections, and validate them."""
        entry: RaspihatsConfigEntry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        coordinator = entry.runtime_data
        if not coordinator.last_update_success:
            return self.async_abort(reason="not_loaded")
        identity = coordinator.identity
        schema = _settings_schema(identity)

        errors: dict[str, str] = {}
        if user_input is not None:
            values = _flatten(user_input)
            timeout = values[CONF_WATCHDOG_TIMEOUT]
            poll_ms = _poll_ms(values.get(CONF_INPUT_READING))
            needed = max(MIN_WATCHDOG_TIMEOUT, WATCHDOG_POLLS * poll_ms / 1000)
            if timeout and timeout < needed:
                errors[SECTION_GENERAL] = "watchdog_too_short"
            else:
                return self.async_create_entry(data=_normalize(identity, values))
        else:
            # Start from what the board holds, so that saving without changes
            # writes nothing to it; the options saved before take precedence.
            try:
                settings = await self.hass.async_add_executor_job(
                    coordinator.board.read_settings
                )
            except BoardError:
                return self.async_abort(reason="not_loaded")
            values = {
                **_options_from_settings(identity, settings),
                **entry.options,
            }
            if identity.inputs:
                values[CONF_INPUT_READING] = _input_reading(identity, values)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, _nest(schema, values)
            ),
            errors=errors,
            description_placeholders={
                "polls": str(WATCHDOG_POLLS),
                "minimum": str(MIN_WATCHDOG_TIMEOUT),
            },
        )


def _settings_schema(identity: BoardIdentity) -> vol.Schema:
    """General, then inputs, then outputs; a section only when it has fields."""

    def channels(labels: tuple[str, ...]) -> SelectSelector:
        return SelectSelector(
            SelectSelectorConfig(
                options=list(labels), multiple=True, mode=SelectSelectorMode.LIST
            )
        )

    sections: dict[vol.Marker, section] = {
        vol.Required(SECTION_GENERAL): section(
            vol.Schema(
                {
                    vol.Required(CONF_WATCHDOG_TIMEOUT): NumberSelector(
                        NumberSelectorConfig(
                            min=0,
                            max=MAX_WATCHDOG_TIMEOUT,
                            step=0.1,
                            unit_of_measurement="s",
                            mode=NumberSelectorMode.BOX,
                        )
                    )
                }
            )
        )
    }

    inputs: dict[vol.Marker, Any] = {}
    if identity.inputs:
        # How the inputs are read, and so whether there is a polling interval:
        # one choice, since a form cannot show a field depending on another.
        readings = [*IRQ_GPIOS] if identity.has_irq else []
        readings += [f"{POLL_PREFIX}{interval}" for interval in POLL_INTERVALS]
        inputs[vol.Required(CONF_INPUT_READING)] = SelectSelector(
            SelectSelectorConfig(
                options=readings,
                mode=SelectSelectorMode.DROPDOWN,
                translation_key=CONF_INPUT_READING,
            )
        )
    if identity.has_input_polarity:
        inputs[vol.Optional(CONF_INVERTED_INPUTS)] = channels(identity.inputs)
    if inputs:
        sections[vol.Required(SECTION_INPUTS)] = section(vol.Schema(inputs))

    if identity.outputs:
        outputs: dict[vol.Marker, Any] = {
            vol.Optional(CONF_SAFE_ON): channels(identity.outputs)
        }
        if identity.has_safety_mask:
            outputs[vol.Optional(CONF_SAFE_HOLD)] = channels(identity.outputs)
        outputs[vol.Optional(CONF_POWER_ON)] = channels(identity.outputs)
        sections[vol.Required(SECTION_OUTPUTS)] = section(vol.Schema(outputs))

    return vol.Schema(sections)


def _input_reading(identity: BoardIdentity, options: dict[str, Any]) -> str:
    """Return the input reading choice the stored options amount to."""
    irq = options.get(CONF_IRQ_GPIO)
    if identity.has_irq and irq in IRQ_GPIOS:
        return irq
    interval = options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
    nearest = min(POLL_INTERVALS, key=lambda choice: abs(choice - interval))
    return f"{POLL_PREFIX}{nearest}"


def _poll_ms(reading: str | None) -> int:
    """Return how often a board is polled with this input reading choice."""
    if reading is None or reading in IRQ_GPIOS:
        return BACKGROUND_POLL_INTERVAL
    return int(reading.removeprefix(POLL_PREFIX))


def _fields(schema: vol.Schema) -> dict[str, vol.Marker]:
    """Every field of the form, by name, with the section it sits in."""
    return {
        str(field): (str(name), field)
        for name, part in schema.schema.items()
        for field in part.schema.schema
    }


def _nest(schema: vol.Schema, values: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Sort flat option values into the form's sections."""
    nested: dict[str, dict[str, Any]] = {}
    for name, (where, _) in _fields(schema).items():
        if name in values:
            nested.setdefault(where, {})[name] = values[name]
    return nested


def _flatten(user_input: dict[str, Any]) -> dict[str, Any]:
    """Merge the submitted sections into the flat options they are stored as."""
    return {key: value for part in user_input.values() for key, value in part.items()}


def _options_from_settings(
    identity: BoardIdentity, settings: BoardSettings
) -> dict[str, Any]:
    # The watchdog exactly as the board holds it, so that a period the options
    # would not allow (one left by a test rig, say) is shown, not rounded away.
    options: dict[str, Any] = {
        CONF_POLL_INTERVAL: DEFAULT_POLL_INTERVAL,
        CONF_WATCHDOG_TIMEOUT: (settings.watchdog_ms or 0) / 1000,
    }
    outputs = identity.outputs
    if outputs:
        options[CONF_SAFE_ON] = mask_to_labels(outputs, settings.safety_value or 0)
        options[CONF_POWER_ON] = mask_to_labels(outputs, settings.power_on_value or 0)
        if settings.safety_mask is not None:
            everything = (1 << len(outputs)) - 1
            options[CONF_SAFE_HOLD] = mask_to_labels(
                outputs, everything & ~settings.safety_mask
            )
    if settings.input_polarity is not None:
        options[CONF_INVERTED_INPUTS] = mask_to_labels(
            identity.inputs, settings.input_polarity
        )
    if identity.has_irq:
        options[CONF_IRQ_GPIO] = IRQ_OFF
    return options


def _normalize(identity: BoardIdentity, values: dict[str, Any]) -> dict[str, Any]:
    """Return the options to store, flat as before the form had sections.

    The input reading choice is stored as the interrupt GPIO and, when
    polling, the interval. Every channel list is stored even when empty: an
    absent list means "leave the board alone" and an empty one "no
    channels", and the form leaves a list out when nothing is ticked, which
    has to read as the second.
    """
    options = dict(values)
    options[CONF_WATCHDOG_TIMEOUT] = round(options[CONF_WATCHDOG_TIMEOUT], 3)
    options.pop(CONF_POLL_INTERVAL, None)
    reading = options.pop(CONF_INPUT_READING, None)
    if reading is not None:
        if reading not in IRQ_GPIOS:
            options[CONF_POLL_INTERVAL] = _poll_ms(reading)
        if identity.has_irq:
            options[CONF_IRQ_GPIO] = reading if reading in IRQ_GPIOS else IRQ_OFF
    for name, (_, field) in _fields(_settings_schema(identity)).items():
        if isinstance(field, vol.Optional):
            options.setdefault(name, [])
    return options
