"""Sensor platform for ANT+."""

from __future__ import annotations
from homeassistant.helpers.entity import EntityCategory

from datetime import timedelta
import threading
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from .adapter_sensor import async_setup_adapter_sensors
from .const import (
    DEFAULT_INACTIVITY_TIMEOUT,
    DOMAIN,
    device_display_name,
    device_model_name,
)
from .entity import AntPlusEntity
from .models import AntDevice
from .receiver import AntPlusReceiver

MAX_ENTITIES_PER_ANT_DEVICE = 96
from .subentries import ensure_sensor_subentry, owned_device


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    receiver: AntPlusReceiver = hass.data[DOMAIN][entry.entry_id]
    adapter_manager = receiver.adapter_manager
    await async_setup_adapter_sensors(
        hass,
        entry,
        adapter_manager,
        async_add_entities,
    )
    timeout = int(entry.options.get("inactivity_timeout", DEFAULT_INACTIVITY_TIMEOUT))
    sensors_subentry_id = ensure_sensor_subentry(hass, entry)
    known_entities: set[tuple[int, str]] = set()
    metric_entities: dict[tuple[int, str], AntPlusSensor] = {}
    pending_metric_updates: set[tuple[int, str]] = set()
    pending_lock = threading.Lock()
    flush_scheduled = False
    availability_cache: dict[tuple[int, str], bool] = {}

    @callback
    def flush_metric_updates() -> None:
        nonlocal flush_scheduled
        with pending_lock:
            pending = tuple(pending_metric_updates)
            pending_metric_updates.clear()
            flush_scheduled = False

        receiver.diagnostics.inc("entity_flushes")
        receiver.diagnostics.inc("entity_flush_identities", len(pending))
        for identity in pending:
            device_id, metric_key = identity
            if identity not in known_entities:
                add_metric_entity(device_id, metric_key)
                continue
            entity = metric_entities.get(identity)
            if entity is not None and entity.hass is not None:
                availability_cache[identity] = entity.available
                receiver.diagnostics.inc("entity_state_writes")
                entity.async_write_ha_state()

    @callback
    def schedule_metric_flush() -> None:
        # A 100 ms window keeps live telemetry responsive while collapsing
        # high-rate ANT RF repetitions into at most 10 HA writes/s per metric.
        hass.loop.call_later(0.1, flush_metric_updates)


    @callback
    def add_metric_entity(device_id: int, metric_key: str) -> None:
        identity = (device_id, metric_key)
        if identity in known_entities:
            return
        device = receiver.devices.get(device_id)
        if device is None or metric_key not in device.metrics:
            return

        device_entity_count = sum(
            1
            for known_device_id, _metric_key in known_entities
            if known_device_id == device_id
        )
        if device_entity_count >= MAX_ENTITIES_PER_ANT_DEVICE:
            return

        known_entities.add(identity)
        receiver.diagnostics.inc("entities_created")
        entity = AntPlusSensor(receiver, device, metric_key, timeout)
        metric_entities[identity] = entity
        availability_cache[identity] = entity.available
        async_add_entities(
            [entity],
            update_before_add=False,
            config_subentry_id=sensors_subentry_id,
        )

    def metric_changed(device: AntDevice, metric_key: str) -> None:
        nonlocal flush_scheduled
        receiver.diagnostics.inc("metric_callbacks")
        identity = (device.device_id, metric_key)
        should_schedule = False
        with pending_lock:
            pending_metric_updates.add(identity)
            if not flush_scheduled:
                flush_scheduled = True
                should_schedule = True
        if should_schedule:
            hass.loop.call_soon_threadsafe(schedule_metric_flush)

    entry.async_on_unload(receiver.add_metric_callback(metric_changed))

    @callback
    def refresh_availability_states(_now=None) -> None:
        """Refresh only entities whose HA-visible availability changed."""
        receiver.diagnostics.inc("global_sensor_refreshes")
        receiver.diagnostics.inc("global_sensor_refresh_checks", len(metric_entities))
        writes = 0
        for identity, entity in tuple(metric_entities.items()):
            if entity.hass is None:
                continue
            available = entity.available
            previous = availability_cache.get(identity)
            availability_cache[identity] = available
            if previous is None or previous == available:
                continue
            writes += 1
            entity.async_write_ha_state()
        if writes:
            receiver.diagnostics.inc("global_sensor_refresh_writes", writes)

    def receiver_state_changed() -> None:
        receiver.diagnostics.inc("global_sensor_state_callbacks")
        hass.loop.call_soon_threadsafe(refresh_availability_states)

    # One receiver-state callback and one inactivity timer for the whole sensor
    # platform. Individual ANT entities must never register their own copies.
    entry.async_on_unload(receiver.add_state_callback(receiver_state_changed))
    entry.async_on_unload(
        async_track_time_interval(
            hass,
            refresh_availability_states,
            timedelta(seconds=5),
        )
    )

    receiver.diagnostics.set_gauge("sensor_state_callback_count", 1)
    receiver.diagnostics.set_gauge("sensor_inactivity_timer_count", 1)

    device_registry = dr.async_get(hass)

    def device_changed(device: AntDevice) -> None:
        def handle() -> None:
            ha_device = owned_device(
                device_registry, (DOMAIN, str(device.device_id)), entry.entry_id
            )
            if ha_device is None:
                return

            changes = {
                "name": device_display_name(device),
            }

            # Do not clear metadata merely because its slow ANT
            # identification page has not been repeated in this session.
            if (
                device.manufacturer_name
                and not device.manufacturer_name.startswith("ANT manufacturer ")
            ):
                changes["manufacturer"] = device.manufacturer_name

            if device.profiles:
                changes["model"] = device_model_name(device)

            if device.software_ver is not None:
                changes["sw_version"] = device.software_ver

            if device.hardware_rev not in (None, 0xFF):
                changes["hw_version"] = str(device.hardware_rev)

            if device.serial_no not in (None, 0xFFFF, 0xFFFFFFFF):
                changes["serial_number"] = str(device.serial_no)

            device_registry.async_update_device(
                ha_device.id,
                **changes,
            )

        hass.loop.call_soon_threadsafe(handle)

    entry.async_on_unload(receiver.add_device_callback(device_changed))

    for device in receiver.snapshot().values():
        for metric_key in device.metrics:
            add_metric_entity(device.device_id, metric_key)


class AntPlusSensor(AntPlusEntity, SensorEntity):
    """A decoded ANT+ metric."""

    def __init__(
        self,
        receiver: AntPlusReceiver,
        device: AntDevice,
        metric_key: str,
        inactivity_timeout: int,
    ) -> None:
        super().__init__(receiver, device, metric_key, inactivity_timeout)
        metric = device.metrics[metric_key]
        self._attr_unique_id = f"{device.device_id}_{metric_key}"
        self._attr_name = metric.name
        self._attr_native_unit_of_measurement = metric.unit
        self._attr_icon = metric.icon
        self._attr_device_class = metric.device_class
        self._attr_state_class = metric.state_class
        if isinstance(metric.entity_category, str):
            self._attr_entity_category = EntityCategory(metric.entity_category)
        else:
            self._attr_entity_category = metric.entity_category
        self._attr_entity_registry_enabled_default = metric.enabled_default

    @property
    def native_value(self) -> Any:
        metric = self.ant_device.metrics.get(self.metric_key)
        return metric.value if metric is not None else None

    async def async_added_to_hass(self) -> None:
        # Live metric writes, receiver-state refreshes and inactivity expiration
        # are all dispatched once globally by async_setup_entry. Per-entity
        # callbacks/timers caused severe fanout on multi-profile running pods.
        await super().async_added_to_hass()



class AntPlusDecoderCoverageSensor(SensorEntity):
    """Profiles with semantic parsers available in this integration."""

    _attr_name = "Decoder Coverage"
    _attr_unique_id = "antplus_decoder_coverage"
    _attr_icon = "mdi:code-json"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, receiver: AntPlusReceiver) -> None:
        self.receiver = receiver

    @property
    def native_value(self):
        from .profile_support import native_profile_types
        from .openant_bridge import supported_profile_types
        return len(native_profile_types() | supported_profile_types())

    @property
    def extra_state_attributes(self):
        from .decoder_adapters import decoder_backend_rows
        from .documented_profiles import (
            DOCUMENTED_FAMILIES_WITHOUT_CONFIRMED_DEVICE_TYPE,
            documented_profile_rows,
        )
        from .profile_support import profile_support_rows
        return {
            "decoder_backends": decoder_backend_rows(),
            "profile_matrix": profile_support_rows(),
            "documented_profiles": documented_profile_rows(),
            "documented_families_without_confirmed_device_type": list(
                DOCUMENTED_FAMILIES_WITHOUT_CONFIRMED_DEVICE_TYPE
            ),
            "raw_fallback_for_all_profiles": True,
        }
