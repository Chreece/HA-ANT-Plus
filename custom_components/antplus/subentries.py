"""Config-subentry ownership helpers for HA ANT+."""
from __future__ import annotations
from types import MappingProxyType
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from .const import DOMAIN

SENSORS_SUBENTRY_UNIQUE_ID = "antplus_sensors"

def adapter_subentry_unique_id(stable_key: str) -> str:
    return f"antplus_adapter:{stable_key}"

def find_subentry_id(entry: ConfigEntry, unique_id: str) -> str | None:
    return next((sid for sid, sub in entry.subentries.items() if sub.unique_id == unique_id), None)

def ensure_subentry(hass, entry, *, subentry_type, title, unique_id, data=None):
    existing = find_subentry_id(entry, unique_id)
    if existing:
        return existing
    sub = ConfigSubentry(data=MappingProxyType(data or {}), subentry_type=subentry_type, title=title, unique_id=unique_id)
    hass.config_entries.async_add_subentry(entry, sub)
    return sub.subentry_id

def ensure_sensor_subentry(hass, entry):
    return ensure_subentry(hass, entry, subentry_type="sensors", title="ANT+ Sensors", unique_id=SENSORS_SUBENTRY_UNIQUE_ID)

def ensure_adapter_subentry(hass, entry, stable_key, title):
    return ensure_subentry(hass, entry, subentry_type="adapter", title=title, unique_id=adapter_subentry_unique_id(stable_key), data={"stable_key": stable_key})

def owned_device(registry, identifier, entry_id):
    """Look up only a device belonging to this entry, on either registry API."""
    lookup = getattr(registry, "async_get_device_by_identifier", None)
    if lookup is not None:
        return lookup(identifier, entry_id)
    return next(
        (device for device in dr.async_entries_for_config_entry(registry, entry_id)
         if identifier in device.identifiers),
        None,
    )


def exclusively_owned(device, entry_id):
    """Older registries can share an entry with an unrelated integration."""
    if hasattr(device, "config_entry_id"):
        return device.config_entry_id == entry_id
    return device.config_entries == {entry_id}


def move_to_subentry(registry, device, entry_id, subentry_id):
    """Keep the original device ID; use the supported API for this HA version."""
    if hasattr(device, "config_subentry_id"):
        if device.config_subentry_id != subentry_id:
            registry.async_update_device(device.id, new_config_subentry_id=subentry_id)
        return
    old_ids = device.config_entries_subentries.get(entry_id, set())
    if subentry_id not in old_ids:
        # Attach before removing the old subentry, so HA never deletes the device.
        registry.async_update_device(
            device.id, add_config_entry_id=entry_id, add_config_subentry_id=subentry_id
        )
    for old_id in old_ids - {subentry_id}:
        registry.async_update_device(
            device.id, remove_config_entry_id=entry_id, remove_config_subentry_id=old_id
        )


def migrate_devices_to_subentries(hass, entry, manager):
    registry = dr.async_get(hass)
    sensors_sid = ensure_sensor_subentry(hass, entry)
    adapter_sids = {k: ensure_adapter_subentry(hass, entry, k, r.adapter.name) for k, r in manager.records.items()}
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if any(domain == DOMAIN and str(value).isdigit() for domain, value in device.identifiers):
            move_to_subentry(registry, device, entry.entry_id, sensors_sid)
            continue
        for key, record in manager.records.items():
            if record.adapter.ha_identifier in device.identifiers:
                sid = adapter_sids[key]
                move_to_subentry(registry, device, entry.entry_id, sid)
                break
