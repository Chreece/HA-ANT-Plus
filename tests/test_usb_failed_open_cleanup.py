"""Partial OpenANT construction must release only the selected driver."""
from unittest.mock import Mock

import pytest

from custom_components.antplus import usb_selected as usb


def test_failed_driver_open_disposes_selected_handle(monkeypatch):
    driver = usb.PhysicalUSB2Driver()
    device = Mock()
    def fail(self):
        self.dev = device
        raise OSError("configuration busy")
    monkeypatch.setattr(usb.USB2Driver, "open", fail)
    dispose = Mock()
    monkeypatch.setattr(usb.driver_module.usb.util, "dispose_resources", dispose)
    old_find = usb.driver_module.usb.core.find
    with pytest.raises(OSError, match="configuration busy"):
        driver.open()
    dispose.assert_called_once_with(device)
    assert usb.driver_module.usb.core.find is old_find


def test_constructor_after_open_failure_stops_partial_ant(monkeypatch):
    driver = Mock(open_succeeded=True)
    worker = Mock()
    worker.is_alive.return_value = True
    stopped = Mock()

    class FakeAnt:
        def __init__(self):
            self._driver = driver
            self._worker_thread = worker
            raise OSError("reset failed")

        def stop(self):
            stopped()

    monkeypatch.setattr(usb.node_module, "Ant", FakeAnt)
    monkeypatch.setattr(usb, "Node", lambda: usb.node_module.Ant())
    old_find_driver = usb.ant_module.find_driver
    with pytest.raises(OSError, match="reset failed"):
        usb.create_selected_node("1008", 1, 4)
    stopped.assert_called_once()
    assert usb.node_module.Ant is FakeAnt
    assert usb.ant_module.find_driver is old_find_driver


def test_cleanup_failure_keeps_original_error_and_fails_closed(monkeypatch):
    driver = usb.PhysicalUSB2Driver()
    device = Mock()

    def fail(self):
        self.dev = device
        raise OSError("configuration busy")

    monkeypatch.setattr(usb.USB2Driver, "open", fail)
    monkeypatch.setattr(
        usb.driver_module.usb.util, "dispose_resources",
        Mock(side_effect=OSError("dispose failed")),
    )
    old_find = usb.driver_module.usb.core.find
    with pytest.raises(usb.USBResourceCleanupError, match="configuration busy.*dispose failed"):
        driver.open()
    assert usb.driver_module.usb.core.find is old_find
