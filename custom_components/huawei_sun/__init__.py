"""Set up the Huawei SUN2000 integration."""

from datetime import timedelta
from typing import TYPE_CHECKING

import voluptuous as vol

from homeassistant.components.modbus import async_get_unit
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, device_registry as dr

from .config_flow import connection_params
from .const import (
    CONF_SCAN_INTERVAL,
    CONF_UNIT_ID,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .coordinator import HuaweiSunCoordinator
from .data import HuaweiSunData
from .vendor.huawei_modbus import HuaweiSun2000

if TYPE_CHECKING:
    from .data import HuaweiSunConfigEntry

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SWITCH,
]

SERVICE_CHARGE_BATTERY_TO_SOC = "charge_battery_to_soc"
SERVICE_CHARGE_BATTERY_FOR_TIME = "charge_battery_for_time"
SERVICE_STOP_BATTERY_CHARGE_DISCHARGE = "stop_battery_charge_discharge"
ATTR_DEVICE_ID = "device_id"
ATTR_TARGET_SOC = "target_soc"
ATTR_DURATION = "duration"
ATTR_POWER = "power"

SERVICE_CHARGE_BATTERY_TO_SOC_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required(ATTR_TARGET_SOC): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=100)
        ),
        vol.Optional(ATTR_POWER): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=20000)
        ),
    }
)

SERVICE_CHARGE_BATTERY_FOR_TIME_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required(ATTR_DURATION): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=1440)
        ),
        vol.Optional(ATTR_POWER): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=20000)
        ),
    }
)

SERVICE_STOP_BATTERY_CHARGE_DISCHARGE_SCHEMA = vol.Schema(
    {vol.Required(ATTR_DEVICE_ID): cv.string}
)


def _get_coordinator(hass: HomeAssistant, device_id: str) -> HuaweiSunCoordinator:
    """Return the loaded coordinator for a Huawei SUN2000 device."""
    device_registry = dr.async_get(hass)
    device_entry = device_registry.async_get(device_id)
    if device_entry is None:
        msg = f"Device {device_id} not found"
        raise HomeAssistantError(msg)

    for entry_id in device_entry.config_entries:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            continue
        if entry.state is not ConfigEntryState.LOADED or entry.runtime_data is None:
            msg = f"Device {device_id} is not loaded"
            raise HomeAssistantError(msg)
        return entry.runtime_data.coordinator

    msg = f"Device {device_id} is not a Huawei SUN2000 device"
    raise HomeAssistantError(msg)


async def _async_handle_charge_battery_to_soc(call: ServiceCall) -> None:
    """Force the battery to charge to a target SOC."""
    coordinator = _get_coordinator(call.hass, call.data[ATTR_DEVICE_ID])
    device = coordinator.device
    if device.battery_settings is None:
        msg = "Battery settings are not available on this device"
        raise HomeAssistantError(msg)

    power = call.data.get(ATTR_POWER)
    if power is not None and device.battery_forced is None:
        msg = "Forced charge power is not available on this device"
        raise HomeAssistantError(msg)

    try:
        await device.battery_settings.write(
            "forcible_target_soc", call.data[ATTR_TARGET_SOC]
        )
        if power is not None:
            await device.battery_forced.write("forcible_charge_power", power)
        if device.battery_forced is not None:
            await device.battery_forced.write("forcible_setting_mode", 1)
        await device.battery_settings.write("forcible_charge_discharge", 1)
    except (AttributeError, ValueError) as err:
        raise HomeAssistantError(str(err)) from err

    await coordinator.async_request_refresh()


async def _async_handle_charge_battery_for_time(call: ServiceCall) -> None:
    """Force the battery to charge for a specified duration."""
    coordinator = _get_coordinator(call.hass, call.data[ATTR_DEVICE_ID])
    device = coordinator.device
    if device.battery_settings is None:
        msg = "Battery settings are not available on this device"
        raise HomeAssistantError(msg)

    power = call.data.get(ATTR_POWER)
    if power is not None and device.battery_forced is None:
        msg = "Forced charge power is not available on this device"
        raise HomeAssistantError(msg)

    try:
        await device.battery_settings.write("forced_period", call.data[ATTR_DURATION])
        if power is not None:
            await device.battery_forced.write("forcible_charge_power", power)
        if device.battery_forced is not None:
            await device.battery_forced.write("forcible_setting_mode", 0)
        await device.battery_settings.write("forcible_charge_discharge", 1)
    except (AttributeError, ValueError) as err:
        raise HomeAssistantError(str(err)) from err

    await coordinator.async_request_refresh()


async def _async_handle_stop_battery_charge_discharge(call: ServiceCall) -> None:
    """Stop forced battery charging or discharging."""
    coordinator = _get_coordinator(call.hass, call.data[ATTR_DEVICE_ID])
    device = coordinator.device
    if device.battery_settings is None:
        msg = "Battery settings are not available on this device"
        raise HomeAssistantError(msg)

    try:
        await device.battery_settings.write("forcible_charge_discharge", 0)
    except (AttributeError, ValueError) as err:
        raise HomeAssistantError(str(err)) from err

    await coordinator.async_request_refresh()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HuaweiSunConfigEntry,
) -> bool:
    """Set up one inverter from a config entry."""
    # The connection is shared between integrations and owned by the modbus
    # integration, which releases this unit when the entry unloads. There is
    # nothing to disconnect here.
    unit = async_get_unit(
        hass,
        entry,
        connection_params(entry.data),
        int(entry.data[CONF_UNIT_ID]),
    )
    device = HuaweiSun2000(unit)

    interval = timedelta(
        seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    )
    coordinator = HuaweiSunCoordinator(
        hass, entry, device, device.async_update, interval
    )
    # The first read establishes the link; a failure becomes ConfigEntryNotReady.
    await coordinator.async_config_entry_first_refresh()

    # Register the inverter device up front; the battery links to its registry id.
    coordinator.register_devices(hass)

    entry.runtime_data = HuaweiSunData(coordinator=coordinator)

    if not hass.services.has_service(DOMAIN, SERVICE_CHARGE_BATTERY_TO_SOC):
        hass.services.async_register(
            DOMAIN,
            SERVICE_CHARGE_BATTERY_TO_SOC,
            _async_handle_charge_battery_to_soc,
            schema=SERVICE_CHARGE_BATTERY_TO_SOC_SCHEMA,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_CHARGE_BATTERY_FOR_TIME):
        hass.services.async_register(
            DOMAIN,
            SERVICE_CHARGE_BATTERY_FOR_TIME,
            _async_handle_charge_battery_for_time,
            schema=SERVICE_CHARGE_BATTERY_FOR_TIME_SCHEMA,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_STOP_BATTERY_CHARGE_DISCHARGE):
        hass.services.async_register(
            DOMAIN,
            SERVICE_STOP_BATTERY_CHARGE_DISCHARGE,
            _async_handle_stop_battery_charge_discharge,
            schema=SERVICE_STOP_BATTERY_CHARGE_DISCHARGE_SCHEMA,
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant,
    entry: HuaweiSunConfigEntry,
) -> bool:
    """Unload one inverter and release its unit."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
