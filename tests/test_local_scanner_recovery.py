"""Regression tests for local ANT USB resource ownership and recovery."""
import threading
from unittest.mock import Mock

from custom_components.antplus import adapter as module


def _adapter(serial="123"):
    return module.AntUsbAdapter("0FCF", "1008", serial=serial, bus=1, address=4)


class ExclusiveStick:
    def __init__(self):
        self.claimed = False
        self.opens = 0
        self.stops = 0
        self.fail = True
        self.started = threading.Event()
        self.closed = threading.Event()

    def open(self, *_):
        if self.claimed:
            raise OSError("USB busy")
        self.claimed = True
        self.opens += 1
        return self

    def set_network_key(self, *_):
        if self.fail:
            raise RuntimeError("network key timeout")

    def new_channel(self, *_):
        return Mock()

    def start(self):
        self.started.set()
        assert self.closed.wait(2)

    def stop(self):
        assert self.claimed, "double cleanup"
        self.claimed = False
        self.stops += 1
        self.closed.set()


def test_timeout_releases_usb_before_retry(monkeypatch):
    stick = ExclusiveStick()
    events = []
    monkeypatch.setattr(module, "create_selected_node", stick.open)
    scanner = module.LocalAdapterScanner(_adapter(), Mock(), lambda *x: events.append(x))
    scanner.start()
    scanner._thread.join(2)
    assert not scanner._thread.is_alive()
    assert not stick.claimed
    assert stick.stops == 1
    assert (False, "network key timeout") in events


def test_retry_backoff_preserves_initial_failure_and_recovers(monkeypatch):
    from types import SimpleNamespace

    clock = [100.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    stick = ExclusiveStick()
    events = []
    attempts = []

    def open_node(*args):
        attempts.append(clock[0])
        if len(attempts) == 2:
            raise OSError("USB busy")
        return stick.open(*args)

    monkeypatch.setattr(module, "create_selected_node", open_node)
    scanner = module.LocalAdapterScanner(_adapter(), Mock(), lambda *x: events.append(x))
    scanner.start()
    scanner.join()
    assert stick.stops == 1
    clock[0] = 104.0
    scanner.start()
    assert attempts == [100.0]
    clock[0] = 105.0
    scanner.start()
    scanner.join()
    assert attempts == [100.0, 105.0]
    assert (False, "USB busy") not in events
    assert events.count((False, "network key timeout")) == 2
    clock[0] = 114.0
    scanner.start()
    assert len(attempts) == 2
    clock[0] = 115.0
    stick.fail = False
    stick.closed.clear()
    scanner.start()
    assert stick.started.wait(2)
    assert scanner.running
    assert (True, None) in events
    assert scanner._first_error is None
    scanner.stop()
    scanner.join()
    assert stick.stops == 2 and not stick.claimed


def test_stop_during_initialization_does_not_revive_worker(monkeypatch):
    stick = ExclusiveStick()
    entered = threading.Event()
    release = threading.Event()

    def initialize(*_):
        entered.set()
        assert release.wait(2)

    stick.set_network_key = initialize
    monkeypatch.setattr(module, "create_selected_node", stick.open)
    events = []
    scanner = module.LocalAdapterScanner(_adapter(), Mock(), lambda *x: events.append(x))
    scanner.start()
    assert entered.wait(2)
    scanner.stop()
    scanner.start()
    assert stick.opens == 1
    assert not scanner.running
    release.set()
    scanner.join()
    assert stick.stops == 1
    assert not stick.started.is_set()
    assert (True, None) not in events
    assert not stick.claimed
    stick.closed.clear()
    scanner.start()
    assert stick.started.wait(2)
    scanner.stop()
    scanner.join()
    assert stick.opens == stick.stops == 2


def test_failed_cleanup_blocks_retry(monkeypatch):
    stick = ExclusiveStick()
    events = []
    stick.stop = Mock(side_effect=RuntimeError("USB close failed"))
    monkeypatch.setattr(module, "create_selected_node", stick.open)
    scanner = module.LocalAdapterScanner(_adapter(), Mock(), lambda *x: events.append(x))
    scanner.start()
    scanner.join()
    scanner.reset_retry()
    scanner.start()
    assert stick.opens == 1
    assert stick.stop.call_count == 1
    assert "network key timeout" in events[-1][1]
    assert "cleanup failed" in events[-1][1]


async def test_manager_keeps_stopping_scanner_and_ignores_stale_status(hass, monkeypatch):
    stick = ExclusiveStick()
    entered = threading.Event()
    release = threading.Event()

    def initialize(*_):
        entered.set()
        assert release.wait(2)

    stick.set_network_key = initialize
    monkeypatch.setattr(module, "create_selected_node", stick.open)
    manager = module.AntAdapterManager(hass, Mock(), Mock())
    a = _adapter()
    key = a.stable_key
    record = module.AdapterPresence(a, local_present=True, desired_capture=True)
    manager.records[key] = record
    manager._sync_local_capture(key)
    assert await hass.async_add_executor_job(entered.wait, 2)
    scanner = manager._local_scanners[key]
    generation = scanner.generation
    record.desired_capture = False
    manager._sync_local_capture(key)
    record.desired_capture = True
    manager._sync_local_capture(key)
    assert manager._local_scanners[key] is scanner
    assert stick.opens == 1
    release.set()
    await hass.async_add_executor_job(scanner.join)
    assert stick.stops == 1
    stick.closed.clear()
    manager._sync_local_capture(key)
    assert await hass.async_add_executor_job(stick.started.wait, 2)
    await hass.async_block_till_done()
    assert record.local_capture_enabled
    manager._set_local_capture_state(key, False, "old error", scanner, generation)
    assert record.local_capture_enabled
    assert record.capture_error is None
    await manager.async_stop()
    assert stick.opens == stick.stops == 2


def test_other_adapter_remains_available_during_failed_initialization(monkeypatch):
    failing, good = ExclusiveStick(), ExclusiveStick()
    good.fail = False

    def open_node(pid, bus, address):
        return (failing if address == 4 else good).open(pid, bus, address)

    monkeypatch.setattr(module, "create_selected_node", open_node)
    second = _adapter("456")
    second.address = 5
    a = module.LocalAdapterScanner(_adapter(), Mock(), Mock())
    b = module.LocalAdapterScanner(second, Mock(), Mock())
    b.start()
    assert good.started.wait(2)
    a.start()
    a.join()
    assert not failing.claimed
    assert b.running and good.claimed
    b.stop()
    b.join()
    assert good.stops == 1


async def test_reconnect_waits_for_old_worker_and_replaces_it(hass, monkeypatch):
    first, second = ExclusiveStick(), ExclusiveStick()
    entered, release = threading.Event(), threading.Event()

    def initialize(*_):
        entered.set()
        assert release.wait(2)

    first.set_network_key = initialize
    second.fail = False
    opens = iter([first, second])
    monkeypatch.setattr(module, "create_selected_node", lambda *args: next(opens).open(*args))
    manager = module.AntAdapterManager(hass, Mock(), Mock())
    a = _adapter()
    key = a.stable_key
    record = module.AdapterPresence(a, local_present=True, desired_capture=True)
    manager.records[key] = record
    manager._sync_local_capture(key)
    assert await hass.async_add_executor_job(entered.wait, 2)
    old = manager._local_scanners[key]
    record.local_present = False
    manager._sync_local_capture(key)
    record.local_present = True
    # Even if the OS reuses the bus/address, wait for the retired worker.
    manager._sync_local_capture(key)
    assert manager._local_scanners[key] is old
    assert second.opens == 0
    release.set()
    await hass.async_add_executor_job(old.join)
    manager._sync_local_capture(key)
    assert await hass.async_add_executor_job(second.started.wait, 2)
    await hass.async_block_till_done()
    current = manager._local_scanners[key]
    assert current is not old and record.local_capture_enabled
    manager._set_local_capture_state(key, False, "old error", old, old.generation)
    assert record.local_capture_enabled and record.capture_error is None
    await manager.async_stop()
    assert first.stops == second.stops == 1
