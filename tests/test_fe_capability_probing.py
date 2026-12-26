"""Regression tests for optional automatic FE-C capability probing."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.antplus import button, number
from custom_components.antplus.const import (
    CONF_FE_CAPABILITY_PROBING,
    DEVICE_TYPE_FITNESS_EQUIPMENT,
    DOMAIN,
)
from custom_components.antplus.control import request_data_page_payload
from custom_components.antplus.models import AntDevice
from custom_components.antplus.receiver import AntPlusReceiver
from custom_components.antplus.sensor import AntPlusSensor


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options, enabled",
    [({}, True), ({CONF_FE_CAPABILITY_PROBING: False}, False),
     ({CONF_FE_CAPABILITY_PROBING: True}, True)],
)
async def test_options_flow_probing_default_and_saved_value(
    hass, enable_custom_integrations, options, enabled
):
    entry = MockConfigEntry(domain=DOMAIN, options=options)
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"]
    assert schema({}) == {"inactivity_timeout": 30, CONF_FE_CAPABILITY_PROBING: enabled}

    submitted = {"inactivity_timeout": 45, CONF_FE_CAPABILITY_PROBING: not enabled}
    result = await manager.async_configure(result["flow_id"], submitted)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert dict(entry.options) == submitted

    result = await manager.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"]({}) == submitted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options, enabled",
    [({}, True), ({CONF_FE_CAPABILITY_PROBING: False}, False),
     ({CONF_FE_CAPABILITY_PROBING: True}, True)],
)
@pytest.mark.parametrize("page", [0x36, 0x37])
async def test_automatic_fe_requests_follow_option(options, enabled, page, monkeypatch):
    device = AntDevice(device_id=123)
    device.profiles.add(DEVICE_TYPE_FITNESS_EQUIPMENT)
    if page == 0x37:
        device.decoder_state["fe_capabilities"] = {"simulation": True}

    receiver = MagicMock()
    receiver.snapshot.return_value = {device.device_id: device}
    entry = MagicMock(entry_id="test", options=options)
    hass = MagicMock()
    hass.data = {DOMAIN: {entry.entry_id: receiver}}
    send = AsyncMock()
    monkeypatch.setattr(button, "async_send", send)
    monkeypatch.setattr(button, "ensure_sensor_subentry", lambda *_: "sensors")
    monkeypatch.setattr(button, "supports_control", lambda *_: False)
    tasks = []

    def create_task(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    hass.async_create_task.side_effect = create_task
    await button.async_setup_entry(hass, entry, MagicMock())
    await asyncio.gather(*tasks)
    if enabled:
        send.assert_awaited_once_with(
            receiver, device.device_id, DEVICE_TYPE_FITNESS_EQUIPMENT,
            request_data_page_payload(page),
        )
    else:
        send.assert_not_awaited()
        assert not device.decoder_state.get("_fe_capabilities_probe_pending")
        assert not device.decoder_state.get("_fe_user_configuration_probe_pending")


@pytest.mark.asyncio
async def test_manual_requests_unlock_only_supported_controls_and_keep_telemetry(monkeypatch):
    profile = DEVICE_TYPE_FITNESS_EQUIPMENT
    device = AntDevice(device_id=123, profiles={profile})
    receiver = AntPlusReceiver()
    receiver.devices[device.device_id] = device
    receiver.adapter_manager = MagicMock()
    receiver.adapter_manager.can_control_device.return_value = True
    entry = MagicMock(entry_id="test", options={CONF_FE_CAPABILITY_PROBING: False})
    hass = MagicMock(loop=asyncio.get_running_loop())
    hass.data = {DOMAIN: {entry.entry_id: receiver}}
    send = AsyncMock()
    monkeypatch.setattr(button, "async_send", send)
    monkeypatch.setattr(button, "ensure_sensor_subentry", lambda *_: "sensors")
    monkeypatch.setattr(number, "ensure_sensor_subentry", lambda *_: "sensors")
    buttons = {}
    numbers = {}

    def collect(target):
        def add(entities, **kwargs):
            target.update({entity.unique_id: entity for entity in entities})
        return add

    async def receive(payload):
        receiver.process_packet(device.device_id, profile, 1, bytes.fromhex(payload))
        await asyncio.sleep(0)

    await button.async_setup_entry(hass, entry, collect(buttons))
    await number.async_setup_entry(hass, entry, collect(numbers))
    await receive("1900500000c80000")  # cadence 80 rpm, power 200 W
    await receive("10000000e8030000")  # speed 1 m/s
    power = AntPlusSensor(receiver, device, "power", 30)
    cadence = AntPlusSensor(receiver, device, "cadence", 30)
    speed = AntPlusSensor(receiver, device, "speed", 30)
    assert power.available and power.native_value == 200
    assert cadence.available and cadence.native_value == 80
    assert speed.available and speed.native_value == 1.0
    assert not numbers
    assert "123_fe_request_user_configuration" not in buttons
    send.assert_not_awaited()

    # A page 54 request is explicit; its response only advertises simulation.
    await buttons["123_fe_request_capabilities"].async_press()
    await receive("36ffffffffffff04")
    manual = buttons["123_fe_request_user_configuration"]
    assert manual.available
    simulation_controls = {
        "123_fe_grade", "123_fe_rolling_resistance", "123_fe_wind_resistance",
        "123_fe_wind_speed", "123_fe_drafting_factor",
    }
    assert set(numbers) == simulation_controls
    send.assert_awaited_once_with(receiver, 123, profile, request_data_page_payload(0x36))

    # Page 55 is optional. Only the response (not the request) unlocks controls.
    await manual.async_press()
    assert set(numbers) == simulation_controls
    await receive("37501dff00104b64")
    user_controls = {
        "123_fe_user_weight", "123_fe_bicycle_weight",
        "123_fe_wheel_diameter", "123_fe_gear_ratio",
    }
    assert set(numbers) == simulation_controls | user_controls
    assert all(numbers[key].available for key in user_controls)
    await receive("1900550000fa0000")  # cadence 85 rpm, power 250 W
    assert power.available and power.native_value == 250
    assert cadence.available and cadence.native_value == 85
    assert speed.available and speed.native_value == 1.0
    assert send.await_args_list == [
        call(receiver, 123, profile, request_data_page_payload(0x36)),
        call(receiver, 123, profile, request_data_page_payload(0x37)),
    ]
    hass.async_create_task.assert_not_called()
    assert not device.decoder_state.get("_fe_capabilities_probe_pending")
    assert not device.decoder_state.get("_fe_user_configuration_probe_pending")

    # Losing a usable control route prevents further requests.
    receiver.adapter_manager.can_control_device.return_value = False
    assert not manual.available
    with pytest.raises(HomeAssistantError):
        await manual.async_press()
    assert send.await_count == 2


@pytest.mark.asyncio
async def test_manual_page_55_requires_simulation_evidence(monkeypatch):
    profile = DEVICE_TYPE_FITNESS_EQUIPMENT
    device = AntDevice(device_id=123, profiles={profile})
    receiver = AntPlusReceiver()
    receiver.devices[device.device_id] = device
    receiver.adapter_manager = MagicMock()
    receiver.adapter_manager.can_control_device.return_value = True
    receiver.process_packet(123, profile, 1, bytes.fromhex("36ffffffffffff00"))
    entity = button.AntFeRequestUserConfigurationButton(receiver, device)
    send = AsyncMock()
    monkeypatch.setattr(button, "async_send", send)
    assert not entity.available
    with pytest.raises(HomeAssistantError):
        await entity.async_press()
    send.assert_not_awaited()
