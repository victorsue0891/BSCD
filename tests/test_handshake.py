import pytest
from PyQt6.QtTest import QTest

import instrument_ui.controller as controller_module
from instrument_ui.app import MainWindow
from instrument_ui.controller import Controller
from instrument_ui.domain import CVConfig, RGB, Well
from instrument_ui.transports import DemoTransport, SerialTransport, Transport


WELLS = {Well(0, y) for y in range(8)}


class Board(Transport):
    source = "serial"

    def __init__(self):
        super().__init__()
        self.commands = []

    def send(self, command):
        self.commands.append(command)


@pytest.fixture
def rig(qapp, tmp_path):
    controller, board = Controller(tmp_path), Board()
    controller.connect_transport(board)
    yield controller, board
    controller.close()


def handshake(board):
    board.line.emit("FW_VERSION: 028")
    board.line.emit("READY 028")


def test_start_requires_matching_ready_after_ack(rig):
    controller, board = rig
    board.line.emit("READY 028")
    assert not controller.ready
    assert board.commands == []
    board.line.emit("FW_VERSION: 028")
    assert board.commands == ["FW_ACK 028"]
    assert not controller.ready
    with pytest.raises(ValueError, match="READY"):
        controller.start("CV", CVConfig(), RGB(), WELLS)
    assert controller.batch is None
    board.line.emit("READY 028")
    board.line.emit("READY 028")
    assert controller.ready
    assert not controller.handshake_timer.isActive()
    controller.start("CV", CVConfig(), RGB(), WELLS)
    assert board.commands == ["FW_ACK 028", "APPCFG_RST 15 2500 -2500 1024"]
    assert controller.batch.settings_reply["handshake"] == {"state": "ready", "version": "028"}


@pytest.mark.parametrize("ending,wire_ending", [("LF", b"\n"), ("CRLF", b"\r\n")])
def test_real_serial_framing_and_ack_line_ending(qapp, tmp_path, ending, wire_ending):
    controller = Controller(tmp_path)
    transport = SerialTransport("/dev/ttyUSB0", ending)

    class Port:
        data = b""

        def __init__(self):
            self.writes = []

        def readAll(self):
            return self.data

        def write(self, data):
            self.writes.append(data)
            return len(data)

        def portName(self):
            return "/dev/ttyUSB0"

        def close(self):
            pass

    port = Port()
    transport.port = port
    transport.open = lambda: setattr(transport, "connected", True)
    controller.connect_transport(transport)

    def feed(data):
        port.data = data
        transport._read()

    try:
        feed(b"FW_VER")
        feed(b"SION: 028\r")
        assert port.writes == []
        feed(b"\nFW_VERSION: 028\n")
        assert port.writes == [b"FW_ACK 028" + wire_ending]
        assert not controller.ready
        feed(b"READY 0")
        assert not controller.ready
        feed(b"28\r\n")
        assert controller.ready
    finally:
        controller.close()


@pytest.mark.parametrize("line", [
    "FW_VERSION: 028 extra", "FW_VERSION: 028 <-- annotation",
    "I (10) BSCD: FW_VERSION: 028", "\x1b[32mFW_VERSION: 028\x1b[0m",
    "FW_VERSION:", "FW_VERSION: 028\ufffd", "FW_VERSION: 28", "FW_VERSION: 029",
])
def test_invalid_or_unsupported_live_versions_never_ack(rig, line):
    controller, board = rig
    board.line.emit(line)
    board.line.emit("READY 028")
    assert not controller.ready
    assert board.commands == []


@pytest.mark.parametrize("line", ["READY", "READY 028 extra", "READY 028 <-- comment", "READY 029"])
def test_bad_ready_never_unlocks(rig, line):
    controller, board = rig
    board.line.emit("FW_VERSION: 028")
    board.line.emit(line)
    assert not controller.ready
    with pytest.raises(ValueError):
        controller.start("CV", CVConfig(), RGB(), WELLS)
    assert board.commands == ["FW_ACK 028"]
    if line == "READY 029":
        board.line.emit("READY 028")
        assert not controller.ready  # Mismatch requires reconnect.


def test_ack_retry_recovers_a_lost_ack_or_ready_without_version_rebroadcast(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(controller_module, "HANDSHAKE_RETRY_MS", 20)
    controller, board = Controller(tmp_path), Board()
    controller.connect_transport(board)
    try:
        board.line.emit("FW_VERSION: 028")
        assert board.commands == ["FW_ACK 028"]
        for _ in range(50):
            QTest.qWait(10)
            if len(board.commands) >= 2:
                break
        assert len(board.commands) >= 2
        assert set(board.commands) == {"FW_ACK 028"}
        board.line.emit("READY 028")
        count = len(board.commands)
        QTest.qWait(60)
        assert controller.ready and len(board.commands) == count
    finally:
        controller.close()


def test_version_flood_does_not_extend_timeout_or_allow_late_ready(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(controller_module, "HANDSHAKE_RETRY_MS", 20)
    monkeypatch.setattr(controller_module, "HANDSHAKE_TIMEOUT_MS", 80)
    controller, board = Controller(tmp_path), Board()
    controller.connect_transport(board)
    try:
        board.line.emit("FW_VERSION: 028")
        for _ in range(30):
            board.line.emit("FW_VERSION: 028")
            QTest.qWait(10)
        assert controller.handshake_state == "timeout"
        assert not controller.ready and not controller.handshake_timer.isActive()
        assert 1 <= len(board.commands) <= 4
        count = len(board.commands)
        board.line.emit("READY 028")
        board.line.emit("FW_VERSION: 028")
        assert not controller.ready and len(board.commands) == count
        replacement = Board()
        controller.connect_transport(replacement)
        handshake(replacement)
        assert controller.ready
    finally:
        controller.close()


def test_ready_received_after_deadline_before_timer_tick_is_rejected(rig, monkeypatch):
    controller, board = rig
    board.line.emit("FW_VERSION: 028")
    monkeypatch.setattr(controller_module, "HANDSHAKE_TIMEOUT_MS", 0)
    board.line.emit("READY 028")
    assert controller.handshake_state == "timeout"
    assert not controller.ready


def test_disconnect_and_mode_switch_cancel_pending_ack(rig):
    controller, board = rig
    board.line.emit("FW_VERSION: 028")
    controller.disconnect()
    controller._handshake_tick()
    board.line.emit("READY 028")  # Old connection cannot unlock a new one.
    assert board.commands == ["FW_ACK 028"]
    assert not controller.ready
    replacement = Board()
    controller.connect_transport(replacement)
    replacement.line.emit("READY 028")
    assert not controller.ready and replacement.commands == []
    replacement.line.emit("FW_VERSION: 028")
    assert controller.handshake_timer.isActive()
    controller.connect_transport(DemoTransport(controller))
    controller._handshake_tick()
    QTest.qWait(10)
    assert not controller.handshake_timer.isActive()
    assert controller.ready
    assert replacement.commands == ["FW_ACK 028"]


@pytest.mark.parametrize("reset_line", ["FW_VERSION: 028", "ESP-ROM:esp32s3-20210327"])
def test_idle_board_restart_requires_fresh_handshake(rig, reset_line):
    controller, board = rig
    handshake(board)
    assert controller.ready
    board.line.emit(reset_line)
    assert not controller.ready
    if reset_line.startswith("ESP-ROM"):
        board.line.emit("READY 028")
        assert not controller.ready
        board.line.emit("FW_VERSION: 028")
    board.line.emit("READY 028")
    assert controller.ready


@pytest.mark.parametrize("line", ["FW_VERSION: 028", "FW_VERSION: 029", "READY 029", "ESP-ROM:esp32s3-20210327"])
def test_board_restart_or_version_change_during_measurement_preserves_data_and_latches(rig, line):
    controller, board = rig
    handshake(board)
    controller.start("CV", CVConfig(), RGB(), WELLS)
    board.line.emit("APPCFG_RST OK")
    board.line.emit("REAL_STEP=1024 STEP_TIME=651")
    board.line.emit("APPVREF_RST=512 APPVBASE_RST=0")
    board.line.emit("XSCAN_FDU START T:0")
    board.line.emit("XS_FDU (1/1): 0,0 VRE=1023 AVG=1 T:1")
    board.line.emit(line)
    assert controller.batch.state == "fault"
    assert controller.hardware_uncertain and not controller.ready
    assert board.commands[-1] == "Q"
    assert len(controller.batch.samples[Well(0, 0)]) == 1
    assert list(controller.store.path.glob("*_export_*/*.csv"))
    count = len(board.commands)
    handshake(board)
    assert not controller.ready and len(board.commands) == count


def test_ack_write_failure_does_not_unlock_or_keep_retrying(rig):
    controller, board = rig

    def failed_write(command):
        raise OSError("UART command not fully queued")

    board.send = failed_write
    board.line.emit("FW_VERSION: 028")
    board.line.emit("READY 028")
    assert not controller.ready and controller.hardware_uncertain
    assert not controller.handshake_timer.isActive()


def test_serial_error_clears_ready_and_duplicate_ready_does_not_recover(rig):
    controller, board = rig
    handshake(board)
    board.error.emit("device removed")
    board.line.emit("READY 028")
    assert not controller.ready and controller.hardware_uncertain
    controller.acknowledge_stopped()
    replacement = Board()
    controller.connect_transport(replacement)
    assert not controller.ready
    handshake(replacement)
    assert controller.ready


def test_ui_start_is_gated_by_ready(qapp, tmp_path):
    window = MainWindow(tmp_path / "data")
    board = Board()
    try:
        window.controller.connect_transport(board)
        window.plate.selected = WELLS.copy()
        window.refresh()
        assert not window.start_btn.isEnabled()
        board.line.emit("FW_VERSION: 028")
        assert not window.start_btn.isEnabled()
        assert "READY" in window.controller.connection_text
        board.line.emit("READY 028")
        assert window.start_btn.isEnabled()
        board.line.emit("ESP-ROM:esp32s3-20210327")
        assert not window.start_btn.isEnabled()
    finally:
        window.close()
