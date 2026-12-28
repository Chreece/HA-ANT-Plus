"""Simulate delayed ANT close events, command failures and scan restoration."""
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
from openant.base.message import Message

from custom_components.antplus import adapter as module

CODE = Message.Code


class RadioChannel:
    def __init__(self, node, channel_id):
        self.node = node
        self.id = channel_id
        self.assigned = True
        self.opened = False

    def close(self):
        assert self.opened
        self.node.trace.append(("close request", self.id))
        self.node.close_requested[self.id].set()
        if self.id not in self.node.delay_close:
            self.node.confirm_close(self.id)
        return self.id, Message.ID.CLOSE_CHANNEL, [0]

    def _assign(self, *_):
        assert not self.assigned and not self.opened
        self.assigned = True
        self.node.trace.append(("assign", self.id))

    def _unassign(self):
        assert not self.opened and self.assigned
        if self.node.fail_stage == "unassign":
            raise OSError("unassign failed")
        self.assigned = False
        self.node.trace.append(("unassign", self.id))

    def open(self):
        assert not self.node.channels[0].opened
        assert self.assigned
        self.opened = True
        self.node.trace.append(("open", self.id))

    def open_rx_scan_mode(self):
        assert self.id == 0
        assert not self.opened
        assert all(not c.assigned for c in self.node.channels[1:])
        if self.node.fail_stage == "resume" and self.node.started.is_set():
            raise OSError("resume failed")
        self.opened = True
        self.node.trace.append(("scan", self.id))

    def set_id(self, *_): pass
    def enable_extended_messages(self, *_): pass
    def set_rf_freq(self, *_): pass
    def set_period(self, *_): pass
    def set_search_timeout(self, *_): pass


class FakeRadio:
    """OpenANT's exact event tuple shape; close ACK can precede channel closure."""
    def __init__(self):
        self._event_cond = threading.Condition()
        self._events = []
        self.channels = []
        self.ant = self
        self.trace = []
        self.delay_close = set()
        self.close_requested = [threading.Event(), threading.Event()]
        self.started = threading.Event()
        self.stopped = threading.Event()
        self.tx_requested = threading.Event()
        self.result = CODE.EVENT_TRANSFER_TX_COMPLETED
        self.fail_stage = None
        self.transmissions = 0
        self.stops = 0

    def event(self, channel_id, code):
        with self._event_cond:
            self._events.append((channel_id, code, [code]))
            self._event_cond.notify_all()

    def confirm_close(self, channel_id):
        self.channels[channel_id].opened = False
        self.trace.append(("closed", channel_id))
        self.event(channel_id, CODE.EVENT_CHANNEL_CLOSED)

    def set_network_key(self, *_): pass

    def new_channel(self, *_):
        if self.channels:
            assert not self.channels[0].opened, "scan not actually closed"
        self.trace.append(("new channel", len(self.channels)))
        channel = RadioChannel(self, len(self.channels))
        self.channels.append(channel)
        return channel

    def send_acknowledged_data(self, channel_id, _payload):
        assert self.channels[channel_id].opened
        self.transmissions += 1
        self.tx_requested.set()
        if self.result is not None:
            self.event(channel_id, self.result)

    def start(self):
        self.started.set()
        assert self.stopped.wait(3)

    def stop(self):
        self.stops += 1
        assert self.stops == 1
        self.stopped.set()


@pytest.fixture
def setup_radio(monkeypatch):
    nodes = []
    radios = []
    receiver = Mock()
    events = []

    def next_node(*_):
        node = radios.pop(0)
        nodes.append(node)
        return node

    monkeypatch.setattr(module, "create_selected_node", next_node)
    monkeypatch.setattr(module, "LOCAL_CHANNEL_EVENT_TIMEOUT", 0.6, raising=False)
    radio = FakeRadio()
    radios.append(radio)
    adapter = module.AntUsbAdapter("0FCF", "1008", serial="fixture", bus=1, address=4)
    scanner = module.LocalAdapterScanner(adapter, receiver, lambda *args: events.append(args))
    scanner.start()
    assert radio.started.wait(1)
    yield scanner, radio, events, radios, receiver
    scanner.stop()
    scanner.join()


def command(scanner):
    scanner.send_acknowledged(
        device_id=1, device_type=17, transmission_type=1,
        payload=bytes(8), period=8192,
    )


def test_delayed_closes_require_fresh_matching_events(setup_radio):
    scanner, radio, _, _, _ = setup_radio
    radio.delay_close = {0, 1}
    radio.event(0, CODE.EVENT_CHANNEL_CLOSED)  # stale same-channel event
    radio.event(7, CODE.EVENT_CHANNEL_CLOSED)  # unrelated event
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(command, scanner)
        assert radio.close_requested[0].wait(1)
        assert len(radio.channels) == 1
        radio.event(1, CODE.EVENT_CHANNEL_CLOSED)  # not scan closure
        assert not radio.tx_requested.wait(0.03)
        radio.confirm_close(0)
        assert radio.close_requested[1].wait(1)
        assert radio.transmissions == 1
        assert not radio.channels[0].opened
        radio.event(0, CODE.EVENT_CHANNEL_CLOSED)
        assert not future.done()
        radio.confirm_close(1)
        future.result(timeout=1)
    assert radio.trace.index(("closed", 0)) < radio.trace.index(("new channel", 1))
    assert radio.trace.index(("closed", 1)) < radio.trace.index(("unassign", 1))
    assert radio.channels[0].opened and scanner.running
    assert (7, CODE.EVENT_CHANNEL_CLOSED, [CODE.EVENT_CHANNEL_CLOSED]) in radio._events
    assert scanner.diagnostic_snapshot()["control_acks"] == 1


def test_repeated_control_reuses_unassigned_slot_and_passive_rx(setup_radio):
    scanner, radio, _, _, receiver = setup_radio
    command(scanner)
    first = radio.channels[1]
    command(scanner)
    assert len(radio.channels) == 2 and radio.channels[1] is first
    assert not first.assigned
    assert radio.transmissions == 2
    scanner._on_data([0]*9+[1, 0, 120, 1])
    scanner._on_data([0]*9+[2, 0, 17, 1])
    assert receiver.process_packet.call_count == 2
    data = scanner.diagnostic_snapshot()
    assert data["phase"] == "scanning"
    assert data["scan_packets"] == 2
    assert data["last_hr_packet_age_s"] is not None
    assert data["last_trainer_packet_age_s"] is not None
    assert data["last_power_packet_age_s"] is None


def test_wrong_channel_ack_cannot_report_success_or_replay(setup_radio):
    scanner, radio, errors, radios, receiver = setup_radio
    radio.result = None
    radio.event(1, CODE.EVENT_TRANSFER_TX_COMPLETED)  # stale
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(command, scanner)
        assert radio.tx_requested.wait(1)
        radio.event(0, CODE.EVENT_TRANSFER_TX_COMPLETED)
        assert not future.done()
        radio.event(1, CODE.EVENT_TRANSFER_TX_FAILED)
        with pytest.raises(RuntimeError, match="control transmission:.*transfer failed"):
            future.result(timeout=1)
    scanner.join()
    assert radio.transmissions == 1 and radio.stops == 1
    assert not scanner.running
    assert any(not enabled and error and "control transmission" in error
               for enabled, error in errors)
    scanner.start()  # backoff, no replay/reopen
    assert radio.stops == 1
    new = FakeRadio()
    radios.append(new)
    scanner.reset_retry()
    scanner.start()
    assert new.started.wait(1)
    assert scanner.running and new.transmissions == 0
    scanner._on_data([0]*9+[1, 0, 120, 1])
    receiver.process_packet.assert_called_once()
    assert scanner.diagnostic_snapshot()["last_hr_packet_age_s"] is not None
    assert scanner.diagnostic_snapshot()["last_transition_error"] is not None


@pytest.mark.parametrize("stage", ["unassign", "resume"])
def test_acknowledged_command_restoration_failure_retires_node(setup_radio, stage):
    scanner, radio, events, _, _ = setup_radio
    radio.fail_stage = stage
    with pytest.raises(RuntimeError, match="Control acknowledged; .*" + stage):
        command(scanner)
    scanner.join()
    assert radio.transmissions == radio.stops == 1
    assert not scanner.running
    assert any(not enabled and error and "Control acknowledged" in error for enabled, error in events)
    assert scanner.diagnostic_snapshot()["control_acks"] == 1


def test_stopping_while_waiting_for_close_does_not_send_or_reopen(setup_radio):
    scanner, radio, events, _, _ = setup_radio
    radio.delay_close = {0}
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(command, scanner)
        assert radio.close_requested[0].wait(1)
        scanner.stop()
        with pytest.raises(RuntimeError, match="capture stopped"):
            future.result(timeout=1)
    scanner.join()
    assert radio.transmissions == 0 and radio.stops == 1
    assert radio.trace.count(("scan", 0)) == 1
    assert not any(error for _, error in events)


def test_close_timeout_recovers_without_inventing_a_command(setup_radio):
    scanner, radio, events, _, _ = setup_radio
    radio.delay_close = {0}
    with pytest.raises(RuntimeError, match="close scan:.*timed out"):
        command(scanner)
    scanner.join()
    assert radio.transmissions == 0 and radio.stops == 1
    assert any(not enabled and error and "close scan" in error for enabled, error in events)


def test_no_packets_after_reopen_is_not_proof_of_failure(setup_radio):
    scanner, radio, _, _, _ = setup_radio
    command(scanner)
    snap = scanner.diagnostic_snapshot()
    assert snap["capture_running"]
    assert snap["last_scan_packet_age_s"] is None
    assert snap["scan_resumed_age_s"] is not None
    assert radio.stops == 0


def test_dead_usb_worker_retires_capture_but_idle_alive_worker_does_not(setup_radio):
    scanner, radio, events, radios, _ = setup_radio
    release = threading.Event()
    radio._worker_thread = threading.Thread(target=lambda: release.wait(2))
    radio._worker_thread.start()
    try:
        # Capture with no incoming packets is perfectly legitimate.
        scanner.start()
        assert scanner.running and radio.stops == 0
    finally:
        release.set()
        radio._worker_thread.join()
    # The outer scan thread is still running but the real worker is gone.
    assert scanner.alive
    scanner.start()
    scanner.join()
    assert radio.stops == 1 and not scanner.running
    assert any(not enabled and error and "worker exited" in error for enabled, error in events)
    new = FakeRadio()
    radios.append(new)
    scanner.reset_retry()
    scanner.start()
    assert new.started.wait(1)
    assert scanner.running
    assert new.transmissions == 0


def test_lost_tx_result_retires_queued_command_without_replay(setup_radio):
    scanner, radio, events, _, _ = setup_radio
    radio.result = None
    with pytest.raises(RuntimeError, match="control transmission:.*timed out"):
        command(scanner)
    scanner.join()
    assert radio.transmissions == radio.stops == 1
    assert radio.trace.count(("scan", 0)) == 1
    assert any(not enabled and error and "timed out" in error for enabled, error in events)


def test_repeated_worker_exits_back_off_until_scan_data_resumes(setup_radio):
    scanner, radio, _, radios, _ = setup_radio

    def exit_worker(node):
        worker = threading.Thread(target=lambda: None)
        worker.start()
        worker.join()
        node._worker_thread = worker
        scanner.start()
        scanner.join()

    exit_worker(radio)
    assert scanner.diagnostic_snapshot()["retry_in_s"] >= 4
    next_radio = FakeRadio()
    radios.append(next_radio)
    scanner.reset_retry()
    scanner.start()
    assert next_radio.started.wait(1)
    exit_worker(next_radio)
    assert scanner.diagnostic_snapshot()["retry_in_s"] >= 9
    final_radio = FakeRadio()
    radios.append(final_radio)
    scanner.reset_retry()
    scanner.start()
    assert final_radio.started.wait(1)
    scanner._on_data([0]*9+[1, 0, 120, 1])
    exit_worker(final_radio)
    assert 4 <= scanner.diagnostic_snapshot()["retry_in_s"] <= 5
