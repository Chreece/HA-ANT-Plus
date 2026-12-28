"""HA ANT+ integration."""

from __future__ import annotations

import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .adapter import AntAdapterManager
from .const import DOMAIN, PLATFORMS
from .receiver import AntPlusReceiver
from .remote import async_register_remote_listener
from .events import async_register_event_dispatcher
from .services import async_register_services, async_unregister_services
from .subentries import exclusively_owned, migrate_devices_to_subentries, owned_device


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> bool:
    """Set up HA ANT+."""
    receiver = AntPlusReceiver()
    receiver.diagnostics.start_watchdog()
    entry.async_on_unload(receiver.diagnostics.stop)
    adapter_manager = AntAdapterManager(hass, entry, receiver)
    receiver.adapter_manager = adapter_manager

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = receiver
    async_register_services(hass, receiver)

    await async_cleanup_legacy_entities(hass, entry)
    await adapter_manager.async_start()
    entry.async_on_unload(adapter_manager.stop)
    migrate_devices_to_subentries(hass, entry, adapter_manager)

    entry.async_on_unload(async_register_event_dispatcher(hass, entry, receiver))

    entry.async_on_unload(
        async_register_remote_listener(
            hass,
            entry,
            receiver,
            adapter_manager,
        )
    )

    await hass.config_entries.async_forward_entry_setups(
        entry,
        PLATFORMS,
    )

    entry.async_on_unload(
        entry.add_update_listener(_async_options_updated)
    )

    return True


async def _async_options_updated(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(
        entry,
        PLATFORMS,
    )

    if not unloaded:
        return False

    receiver = hass.data[DOMAIN].pop(entry.entry_id)
    await receiver.adapter_manager.async_stop()

    if not hass.data[DOMAIN]:
        async_unregister_services(hass)
        hass.data.pop(DOMAIN)

    return True


async def async_cleanup_legacy_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> None:
    """Remove old hub/global capture entities; physical devices stay."""
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)

    unwanted_suffixes = {
        # Component-only OpenANT fields superseded by canonical composite
        # metrics or preserved losslessly by the Raw Data diagnostic.
        "_page_specific",
        "_voltage_coarse",
        "_voltage_fractional",
        "_manufacturer_id_lsb",
        # Pre-2026.8.5 OpenANT HR aliases duplicated native HR entities.
        "_beat_count",
        "_beat_time",
        "_capture_toggle",
    }

    obsolete_unique_ids = {
        "antplus_capture",
        "antplus_capture_status",
        "antplus_capture_last_error",
        "antplus_cleanup_stale_devices",
        "antplus_receiver_state",
        "antplus_confirmed_devices",
        "antplus_discovery_candidates",
        "antplus_last_error",
        "antplus_decoder_coverage",
    }

    for entity in list(entity_registry.entities.values()):
        if entity.platform != DOMAIN:
            continue

        unique_id = entity.unique_id or ""
        if (
            unique_id in obsolete_unique_ids
            or any(unique_id.endswith(suffix) for suffix in unwanted_suffixes)
            # Bare `status` used to be emitted by OpenANT for unrelated
            # profile/battery dataclasses. Status metrics are now namespaced
            # (for example battery_status or lev_status), so the old generic
            # entity is always obsolete.
            or re.fullmatch(r"\d+_status", unique_id) is not None
            or re.search(r"_profile_\d+_page_\d+_raw$", unique_id) is not None
        ):
            entity_registry.async_remove(entity.entity_id)

    hub = owned_device(
        device_registry,
        (DOMAIN, "hub"),
        entry.entry_id,
    )
    if hub is not None and exclusively_owned(hub, entry.entry_id):
        device_registry.async_remove_device(hub.id)

    obsolete_sensors_parent = owned_device(
        device_registry,
        (DOMAIN, "sensors"),
        entry.entry_id,
    )
    if (
        obsolete_sensors_parent is not None
        and exclusively_owned(obsolete_sensors_parent, entry.entry_id)
    ):
        device_registry.async_remove_device(obsolete_sensors_parent.id)


    integration_device = owned_device(
        device_registry,
        (DOMAIN, "integration"),
        entry.entry_id,
    )
    if integration_device is not None and exclusively_owned(integration_device, entry.entry_id):
        device_registry.async_remove_device(integration_device.id)
