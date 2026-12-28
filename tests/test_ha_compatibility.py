"""HA registry and unit compatibility regression coverage for issue #28."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from homeassistant.components.sensor.const import DEVICE_CLASS_UNITS
from homeassistant.helpers import device_registry as dr, entity_registry as er
from openant.devices.environment import EnvironmentData
from openant.devices.power_meter import PowerData
from openant.devices.tire_pressure_monitor import TirePressureData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.antplus.button import async_cleanup_stale_raw_devices
from custom_components.antplus.const import DOMAIN
from custom_components.antplus.models import AntDevice
from custom_components.antplus.openant_bridge import _dataclass_to_metrics
from custom_components.antplus.receiver import AntPlusReceiver
from custom_components.antplus.sensor import AntPlusSensor
from custom_components.antplus.subentries import (
    ensure_sensor_subentry,
    exclusively_owned,
    migrate_devices_to_subentries,
    move_to_subentry,
    owned_device,
)


@pytest.mark.parametrize(
    "page,data,key,value,unit,device_class",
    [
        ("power", PowerData(average_power=185), "average_power", 185, "W", "power"),
        ("power", PowerData(instantaneous_power=187), "power", 187, "W", "power"),
        ("power", PowerData(left_power=95, right_power=90), "left_power", 95, "W", "power"),
        ("environment", EnvironmentData(temperature=21.5), "temperature", 21.5, "°C", "temperature"),
        ("tpms", TirePressureData(pressure=2100), "pressure", 2100, "mbar", "pressure"),
    ],
)
def test_openant_unit_reaches_ha_sensor(page, data, key, value, unit, device_class):
    metric = next(m for m in _dataclass_to_metrics(page, data) if m.key == key)
    assert (metric.value, metric.unit, metric.device_class) == (value, unit, device_class)
    device = AntDevice(device_id=49673, metrics={key: metric})
    receiver = AntPlusReceiver()
    receiver.devices[device.device_id] = device
    sensor = AntPlusSensor(receiver, device, key, 30)
    assert sensor.native_unit_of_measurement == unit
    assert sensor.native_value == value
    assert unit in DEVICE_CLASS_UNITS[sensor.device_class]
    assert sensor.unique_id == f"49673_{key}"


def test_modern_scoped_lookup_and_move_without_deprecated_apis():
    device = SimpleNamespace(id="mine", config_entry_id="entry", config_subentry_id=None)
    registry = SimpleNamespace(
        async_get_device_by_identifier=Mock(return_value=device),
        async_update_device=Mock(),
    )
    identifier = (DOMAIN, "49673")
    assert owned_device(registry, identifier, "entry") is device
    registry.async_get_device_by_identifier.assert_called_once_with(identifier, "entry")
    assert exclusively_owned(device, "entry")
    assert not exclusively_owned(device, "other")
    assert not exclusively_owned(SimpleNamespace(config_entries={"entry", "other"}), "entry")
    move_to_subentry(registry, device, "entry", "sensors")
    registry.async_update_device.assert_called_once_with("mine", new_config_subentry_id="sensors")
    device.config_subentry_id = "sensors"
    move_to_subentry(registry, device, "entry", "sensors")
    assert registry.async_update_device.call_count == 1


@pytest.mark.asyncio
async def test_real_registry_migration_and_scoped_lookup(hass):
    entry = MockConfigEntry(domain=DOMAIN)
    other = MockConfigEntry(domain="other")
    entry.add_to_hass(hass)
    other.add_to_hass(hass)
    registry = dr.async_get(hass)
    sensor = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "49673")}, name="ANT sensor",
    )
    adapter = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "usb:fixture")}, name="USB",
    )
    unrelated = registry.async_get_or_create(
        config_entry_id=other.entry_id, identifiers={(DOMAIN, "49673" if hasattr(registry, "async_get_device_by_identifier") else "12345")}, name="Other",
    )
    registry.async_update_device(sensor.id, name_by_user="My sensor")
    manager = SimpleNamespace(records={"fixture": SimpleNamespace(
        adapter=SimpleNamespace(name="USB", ha_identifier=(DOMAIN, "usb:fixture"))
    )})
    migrate_devices_to_subentries(hass, entry, manager)
    migrate_devices_to_subentries(hass, entry, manager)
    actual = owned_device(registry, (DOMAIN, "49673"), entry.entry_id)
    assert actual.id == sensor.id
    assert actual.name_by_user == "My sensor"
    sid = ensure_sensor_subentry(hass, entry)
    actual_adapter = owned_device(registry, (DOMAIN, "usb:fixture"), entry.entry_id)
    assert actual_adapter.id == adapter.id
    other_sid = next(s for s, sub in entry.subentries.items()
                     if sub.unique_id == "antplus_adapter:fixture")
    if hasattr(actual, "config_subentry_id"):
        assert actual.config_subentry_id == sid
        assert actual_adapter.config_subentry_id == other_sid
    else:
        assert actual.config_entries_subentries[entry.entry_id] == {sid}
        assert actual_adapter.config_entries_subentries[entry.entry_id] == {other_sid}
    assert owned_device(registry, next(iter(unrelated.identifiers)), other.entry_id).id == unrelated.id
    assert owned_device(registry, (DOMAIN, "unrelated"), entry.entry_id) is None


@pytest.mark.asyncio
async def test_cleanup_removes_only_owned_raw_devices(hass):
    entry = MockConfigEntry(domain=DOMAIN)
    other = MockConfigEntry(domain="other")
    entry.add_to_hass(hass)
    other.add_to_hass(hass)
    registry = dr.async_get(hass)
    entities = er.async_get(hass)
    mine = registry.async_get_or_create(config_entry_id=entry.entry_id,
                                        identifiers={(DOMAIN, "12345")})
    theirs = registry.async_get_or_create(config_entry_id=other.entry_id,
                                          identifiers={(DOMAIN, "67890")})
    for dev, owner, ident in ((mine, entry, 12345), (theirs, other, 67890)):
        entities.async_get_or_create("sensor", DOMAIN, f"{ident}_profile_69_last_page",
                                    config_entry=owner, device_id=dev.id)
    assert await async_cleanup_stale_raw_devices(hass, entry, AntPlusReceiver()) == [12345]
    assert registry.async_get(mine.id) is None
    assert registry.async_get(theirs.id) is not None
