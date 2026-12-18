import csv
from pathlib import Path

import pytest
from PyQt6.QtTest import QTest

from instrument_ui.controller import Controller
from instrument_ui.domain import CAConfig, CVConfig, RGB, Well
from instrument_ui.transports import DemoTransport, Transport


class FakeSerial(Transport):
    source = "serial"

    def __init__(self):
        super().__init__()
        self.commands = []

    def open(self):
        super().open()
        self.line.emit("FW_VERSION: 028")

    def send(self, command):
        self.commands.append(command)
        if command == "FW_ACK 028":
            self.line.emit("READY 028")


@pytest.fixture
def rig(qapp, tmp_path):
    controller = Controller(tmp_path)
    transport = FakeSerial()
    controller.connect_transport(transport)
    assert controller.ready
    assert transport.commands == ["FW_ACK 028"]
    transport.commands.clear()  # The following cases exercise measurement commands.
    yield controller, transport
    controller.close()


def configure(controller, transport, columns=(0,)):
    controller.start("CV", CVConfig(), RGB(1, 2, 3), {Well(x, y) for x in columns for y in range(8)})
    transport.line.emit("APPCFG_RST OK")
    transport.line.emit("REAL_STEP=1024 STEP_TIME=651")
    transport.line.emit("APPVREF_RST=512 APPVBASE_RST=0")


def test_configuration_barrier(rig):
    controller, transport = rig
    controller.start("CV", CVConfig(), RGB(), {Well(0, y) for y in range(8)})
    transport.line.emit("APPCFG_RST OK")
    assert len(transport.commands) == 1
    transport.line.emit("REAL_STEP=1024 STEP_TIME=651")
    assert len(transport.commands) == 1
    transport.line.emit("APPVREF_RST=512 APPVBASE_RST=0")
    assert transport.commands[-1] == "VRE_XSCAN_FDU 0 0 0 0 1"
    transport.line.emit("APPCFG_RST OK")
    assert len(transport.commands) == 2


def test_fdu_full_column_preserves_acquisition_order_and_voltage(rig):
    c, t = rig
    configure(c, t)
    t.line.emit("VRE_XSCAN_FDU OK")
    assert c.batch.state == "await_start"
    t.line.emit("XSCAN_FDU START T:0")
    steps = list(range(1023, -1, -1)) + list(range(1024))
    for i, step in enumerate(steps):
        for y in range(8):
            t.line.emit(f"XS_FDU (1/1): 0,{y} VRE={step} AVG={i}.5 T:{8*i+y}")
    t.line.emit("XSCAN_FDU END T:16384 ELAPSED:16384")
    QTest.qWait(5)
    assert c.batch.state == "complete"
    assert len(list(c.store.path.glob("*_export_*/*.csv"))) == 8
    with next(c.store.path.glob("*_export_*/*_1A.csv")).open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert [float(row["vre_raw"]) for row in rows] == steps
    assert [float(row["avg_raw"]) for row in rows] == [i + 0.5 for i in range(2048)]
    volts = [float(row["voltage_v"]) for row in rows]
    assert min(volts) == -2.5 and max(volts) == 2.5
    assert volts[:1024] == sorted(volts[:1024]) == volts[1024:][::-1]


def test_fud_response_does_not_start_or_retry_live_fdu(rig):
    c, t = rig
    configure(c, t)
    t.line.emit("XSCAN_FUD START T:10")
    assert c.batch.state == "fault" and "FUD" in c.batch.reason
    assert t.commands[-2:] == ["VRE_XSCAN_FDU 0 1 2 3 1", "Q"]


def test_explicit_1024_start_keeps_one_scale_for_both_branches(rig):
    c, t = rig
    configure(c, t)
    t.line.emit("XSCAN_FDU START T:10")
    for i, code in enumerate((1024, 512, 0, 512, 1024)):
        t.line.emit(f"XS_FDU (1/1): 0,0 VRE={code} AVG=1 T:{11+i}")
    c.stop()
    t.line.emit("XSCAN_FDU END T:20 ELAPSED:10")
    assert c.batch.metadata()["cv_scan"]["vre_at_lower_mv"] == 1024
    with next(c.store.path.glob("*_export_*/*_1A.csv")).open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert [float(row["voltage_v"]) for row in rows] == [-2.5, 0, 2.5, 0, -2.5]


@pytest.mark.parametrize("codes", [(512, 511), (1023, 1024)])
def test_unexpected_fdu_range_keeps_raw_data_without_false_voltage(rig, codes):
    c, t = rig
    configure(c, t)
    t.line.emit("XSCAN_FDU START T:10")
    for i, code in enumerate(codes):
        t.line.emit(f"XS_FDU (1/1): 0,0 VRE={code} AVG=1 T:{11+i}")
    assert c.batch.state == "running"
    assert c.batch.voltage_warning and c.batch.voltage_config is None
    c.stop()
    t.line.emit("XSCAN_FDU END T:13 ELAPSED:3")
    with next(c.store.path.glob("*_export_*/*_1A.csv")).open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert [float(row["vre_raw"]) for row in rows] == list(codes)
    assert "voltage_v" not in rows[0]


def test_fdu_stop_accepts_end_and_keeps_partial_data(rig):
    c, t = rig
    configure(c, t)
    t.line.emit("XSCAN_FDU START T:10")
    t.line.emit("XS_FDU (1/1): 0,0 VRE=1023 AVG=1 T:11")
    c.stop()
    t.line.emit("XSCAN_FDU END T:12 ELAPSED:2")
    assert c.batch.state == "interrupted"
    assert t.commands[-1] == "Q"
    assert c.batch.samples[Well(0, 0)][0].vre == 1023


def test_partial_column_and_ca_do_not_send_live_commands(rig):
    c, t = rig
    with pytest.raises(ValueError, match="完整欄"):
        c.start("CV", CVConfig(), RGB(), {Well(0, 0)})
    with pytest.raises(ValueError, match="CA"):
        c.start("CA", CAConfig(), RGB(), {Well(0, y) for y in range(8)})
    assert t.commands == []


def test_column_finishes_only_on_end_and_next_column_is_sequential(rig):
    c, t = rig
    configure(c, t, (0, 1))
    t.line.emit("XSCAN_FDU START T:10")
    for y in range(8):
        t.line.emit(f"XS_FDU (1/1): 0,{y} VRE=1023 AVG=0.1 T:{11+y}")
    assert c.batch.well_states[Well(0, 0)] == "running"
    assert len(t.commands) == 2
    t.line.emit("XSCAN_FDU END T:30 ELAPSED:20")
    t.line.emit("XSCAN_FDU END T:30 ELAPSED:20")
    QTest.qWait(1)
    assert t.commands == ["APPCFG_RST 15 2500 -2500 1024", "VRE_XSCAN_FDU 0 1 2 3 1", "VRE_XSCAN_FDU 1 1 2 3 1"]
    assert all(c.batch.well_states[Well(0, y)] == "complete" for y in range(8))
    assert c.batch.state == "await_start"


@pytest.mark.parametrize("fault_line", [
    "ESP-ROM:esp32s3-20210327",
    "XS_FDU (1/1): 1,0 VRE=1023 AVG=0.1 T:11",
    "ERROR invalid configuration",
])
def test_fault_stops_without_retry_and_keeps_data(rig, fault_line):
    c, t = rig
    configure(c, t)
    t.line.emit("XSCAN_FDU START T:10")
    t.line.emit("XS_FDU (1/1): 0,0 VRE=1023 AVG=0.1 T:11")
    t.line.emit(fault_line)
    assert c.batch.state == "fault"
    assert c.hardware_uncertain
    assert t.commands[-1] == "Q"
    assert len(c.batch.samples[Well(0, 0)]) == 1
    assert list(c.store.path.glob("*_export_*/*.csv"))
    with pytest.raises(ValueError):
        c.start("CV", CVConfig(), RGB(), {Well(0, y) for y in range(8)})


def test_stop_timeout_preserves_partial_data_and_latches(rig):
    c, t = rig
    configure(c, t)
    t.line.emit("XSCAN_FDU START T:10")
    t.line.emit("XS_FDU (1/1): 0,0 VRE=1023 AVG=1 T:11")
    c.stop()
    assert c.batch.state == "stopping"
    c._timed_out()
    assert c.hardware_uncertain
    assert c.batch.state == "fault"
    assert c.batch.well_states[Well(0, 0)] == "interrupted"
    assert sum(cmd.startswith("VRE_XSCAN") for cmd in t.commands) == 1
    c.acknowledge_stopped()
    assert not c.hardware_uncertain
    assert c.transport is None


def test_recording_replay(qapp, tmp_path):
    c = Controller(tmp_path)
    c.replay(Path(__file__).resolve().parents[1] / "RefTxt1006.txt")
    for _ in range(150):
        QTest.qWait(20)
        if not c.busy:
            break
    assert c.batch.state == "complete"
    assert c.batch.firmware == "028"
    assert sum(map(len, c.batch.samples.values())) == 8208
    assert all(state == "complete" for state in c.batch.well_states.values())
    assert len(list(c.store.path.glob("*_export_*/*.csv"))) == 8
    c.close()


def test_replay_truncated_after_previous_column_end(qapp, tmp_path):
    path = tmp_path / "partial.txt"
    path.write_text("\n".join([
        "XSCAN_FUD START T:0", "XS_FUD (1/1): 0,0 VRE=0 AVG=1 T:1",
        "XSCAN_FUD END T:2 ELAPSED:2", "XSCAN_FUD START T:3",
        "XS_FUD (1/1): 1,0 VRE=0 AVG=1 T:4",
    ]), encoding="utf-8")
    c = Controller(tmp_path / "data")
    c.replay(path)
    QTest.qWait(80)
    assert c.batch.state == "interrupted"
    assert c.batch.well_states[Well(0, 0)] == "complete"
    assert c.batch.well_states[Well(1, 0)] == "interrupted"
    c.close()


def test_demo_arbitrary_wells_and_ca(qapp, tmp_path):
    c = Controller(tmp_path)
    c.connect_transport(DemoTransport(c))
    c.start("CA", CAConfig(duration_s=0.2, interval_s=0.1), RGB(), {Well(2, 4), Well(8, 1)})
    QTest.qWait(100)
    assert c.batch.state == "complete"
    assert set(c.batch.samples) == {Well(2, 4), Well(8, 1)}
    assert all(len(s) == 3 for s in c.batch.samples.values())
    c.close()


def test_journal_failure_sends_stop_and_keeps_memory(rig):
    c, t = rig
    configure(c, t)
    t.line.emit("XSCAN_FDU START T:10")
    t.line.emit("XS_FDU (1/1): 0,0 VRE=1023 AVG=1 T:11")
    def disk_full(*args):
        raise OSError("disk full")
    c.store.record = disk_full
    t.line.emit("XS_FDU (1/1): 0,1 VRE=1023 AVG=1 T:12")
    assert c.batch.state == "fault"
    assert c.storage_failed
    assert c.hardware_uncertain
    assert t.commands[-1] == "Q"
    assert c.batch.samples[Well(0, 0)][0].avg == 1
