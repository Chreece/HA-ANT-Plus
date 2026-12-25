"""Regression tests for optional automatic FE-C capability probing."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest

from custom_components.antplus import button
from custom_components.antplus.config_flow import AntPlusOptionsFlow
from custom_components.antplus.const import (
    CONF_FE_CAPABILITY_PROBING,
    DEVICE_TYPE_FITNESS_EQUIPMENT,
    DOMAIN,
)
from custom_components.antplus.control import request_data_page_payload
from custom_components.antplus.models import AntDevice


@pytest.mark.parametrize(
    "options, enabled",
    [({}, False), ({CONF_FE_CAPABILITY_PROBING: False}, False),
     ({CONF_FE_CAPABILITY_PROBING: True}, True)],
)
def test_options_flow_probing_default_and_saved_value(options, enabled):
    flow = AntPlusOptionsFlow()
    entry = MagicMock(options=options)
    with (
        patch.object(
            AntPlusOptionsFlow, "config_entry", new_callable=PropertyMock, return_value=entry
        ),
        patch.object(flow, "async_show_form") as show_form,
        patch.object(flow, "async_create_entry") as create_entry,
    ):
        asyncio.run(flow.async_step_init())
        schema = show_form.call_args.kwargs["data_schema"]
        assert schema({}) == {"inactivity_timeout": 30, CONF_FE_CAPABILITY_PROBING: enabled}
        submitted = {"inactivity_timeout": 45, CONF_FE_CAPABILITY_PROBING: not enabled}
        asyncio.run(flow.async_step_init(schema(submitted)))
        create_entry.assert_called_once_with(title="", data=submitted)


@pytest.mark.parametrize(
    "options, enabled",
    [({}, False), ({CONF_FE_CAPABILITY_PROBING: False}, False),
     ({CONF_FE_CAPABILITY_PROBING: True}, True)],
)
@pytest.mark.parametrize("page", [0x36, 0x37])
def test_automatic_fe_requests_follow_option(options, enabled, page, monkeypatch):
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

    async def run_setup():
        tasks = []

        def create_task(coro):
            task = asyncio.create_task(coro)
            tasks.append(task)
            return task

        hass.async_create_task.side_effect = create_task
        await button.async_setup_entry(hass, entry, MagicMock())
        await asyncio.gather(*tasks)

    asyncio.run(run_setup())
    if enabled:
        send.assert_awaited_once_with(
            receiver, device.device_id, DEVICE_TYPE_FITNESS_EQUIPMENT,
            request_data_page_payload(page),
        )
    else:
        send.assert_not_awaited()
        assert not device.decoder_state.get("_fe_capabilities_probe_pending")
        assert not device.decoder_state.get("_fe_user_configuration_probe_pending")
