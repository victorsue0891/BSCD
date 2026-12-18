import csv
import json
import pytest

from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QFileDialog, QPushButton

from instrument_ui.app import MainWindow, STYLE
from instrument_ui import widgets
from instrument_ui.domain import Batch, CAConfig, CVConfig, RGB, Sample, Well, demo_ranking
from instrument_ui.storage import SessionStore
from instrument_ui.widgets import ResultPage


def test_export_keeps_cycles_raw_values_and_unique_names(tmp_path):
    well = Well(0, 0)
    batch = Batch("CV", "serial", {well}, CVConfig(), RGB(), firmware="028")
    batch.samples[well] = [Sample(well, cycle, 2, 1, -0.2, 42, f"raw {cycle}") for cycle in (1, 2)]
    store = SessionStore(tmp_path, batch)
    first, second = store.export(), store.export()
    assert first != second
    rows = list(csv.DictReader(next(first.glob("*.csv")).open(encoding="utf-8-sig")))
    assert [r["cycle"] for r in rows] == ["1", "2"]
    assert rows[0]["vre_raw"] == "1"
    assert float(rows[0]["voltage_v"]) == pytest.approx(2.5 - 5 / 1023)
    assert rows[0]["avg_raw"] == "-0.2"
    assert rows[0]["raw_line"] == "raw 1"
    metadata = json.loads((first / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["cv_scan"] == {"command": "VRE_XSCAN_FDU", "vre_at_lower_mv": 1023, "vre_at_upper_mv": 0}
    units = metadata["units"]
    assert units == {"VRE": "step", "voltage_v": "V", "AVG": None, "T": None}
    store.close()


@pytest.mark.parametrize("resolution", [256, 512, 1024])
def test_cv_scan_voltage_uses_configured_limits_in_both_directions(resolution):
    config = CVConfig(lower_mv=-700, upper_mv=1300, resolution=resolution)
    steps = list(range(resolution - 1, -1, -1)) + list(range(resolution))
    volts = [config.voltage_v(vre) for vre in steps]
    assert volts[0] == -0.7
    assert volts[resolution - 1] == 1.3
    assert volts == volts[::-1]
    assert all(a < b for a, b in zip(volts, volts[1:resolution]))


def test_partial_cv_plot_and_csv_use_same_voltage_scale(qapp, tmp_path, monkeypatch):
    well = Well(5, 0)
    batch = Batch("CV", "serial", {well}, CVConfig(), RGB(), state="interrupted")
    batch.samples[well] = [Sample(well, 1, 1, step, 3.5, tick, f"VRE={step}")
                           for tick, step in enumerate((1023, 682))]
    store = SessionStore(tmp_path, batch)
    path = store.export()
    store.close()
    with next(path.glob("*.csv")).open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert [int(row["vre_raw"]) for row in rows] == [1023, 682]
    assert [float(row["voltage_v"]) for row in rows] == pytest.approx([-2.5, -2.5 + 5 / 3])

    labels = {}
    paths = []

    class RecordingPainter(widgets.QPainter):
        def drawText(self, rect, flags, text):
            labels[text] = rect.center().x()
            super().drawText(rect, flags, text)

        def drawPath(self, path):
            paths.append(path.currentPosition().x())
            super().drawPath(path)

    monkeypatch.setattr(widgets, "QPainter", RecordingPainter)
    plot = widgets.CurveWidget(batch, well)
    plot.grab()
    assert "Voltage (V)" in labels and "AVG（原始值）" in labels
    assert {"-2.5", "-1.5", "-0.5", "0.5", "1.5", "2.5"} <= labels.keys()
    assert paths[-1] == pytest.approx(labels["-2.5"] + (labels["2.5"] - labels["-2.5"]) / 3)


@pytest.mark.parametrize("mode,source,config", [
    ("CV", "replay", CVConfig()), ("CA", "demo", CAConfig()),
])
def test_export_without_scan_settings_keeps_raw_data(tmp_path, mode, source, config):
    well = Well(0, 0)
    batch = Batch(mode, source, {well}, config, RGB())
    batch.samples[well] = [Sample(well, 1, 1, 42, 3.5, 123, "raw")]
    store = SessionStore(tmp_path, batch)
    path = store.export()
    store.close()
    with next(path.glob("*.csv")).open(encoding="utf-8-sig") as f:
        row = next(csv.DictReader(f))
    assert "voltage_v" not in row and row["vre_raw"] == "42"
    assert "voltage_v" not in batch.metadata()["units"]


def test_demo_ranking_has_no_hardware_claims():
    wells = {Well(0, y) for y in range(5)}
    batch = Batch("CV", "demo", wells, CVConfig(), RGB())
    for w in wells:
        batch.samples[w] = [Sample(w, 1, 1, 0, w.y, 0, "")]
        batch.well_states[w] = "complete"
    ranks = demo_ranking(batch)
    assert list(ranks.values()) == [0, 0, 1, 2, 3]
    batch.source = "serial"
    assert demo_ranking(batch) == {}


@pytest.mark.parametrize("height", [480, 600])
def test_touch_layout_rgb_mapping_and_full_workflow(qapp, tmp_path, height):
    qapp.setStyle("Fusion")
    qapp.setStyleSheet(STYLE)
    w = MainWindow(tmp_path)
    if height == 480:
        w.resize(800, height)
    w.show()
    w.connect_demo()
    boot = w.pages.widget(0)
    assert not boot.background.isNull()
    assert not w.header.isVisible()
    boot.mode_buttons[0].click()
    assert w.pages.currentIndex() == 1
    assert w.header.isVisible()
    w.resolution.setCurrentText("256")
    w.settings_next()
    w.rgb_spins["R"].setValue(11)
    w.rgb_spins["B"].setValue(22)
    w.rgb_spins["G"].setValue(33)
    assert w.rgb() == RGB(11, 33, 22)
    w.show_page(4)
    w.plate.selected = {Well(5, y) for y in range(8)}
    w.start_measurement()
    for _ in range(200):
        QTest.qWait(20)
        if not w.controller.busy:
            break
    assert w.size().width() == 800 and w.size().height() == height
    assert w.controller.batch.state == "complete"
    assert sum(len(s) for s in w.controller.batch.samples.values()) == 4096
    assert all(w.controller.batch.well_states[s] == "complete" for s in w.plate.selected)
    assert w.save_btn.isEnabled()
    assert not w.start_btn.isEnabled()
    well = Well(5, 0)
    w.inspect_well(well)
    assert w.pages.currentWidget() is w.result_page
    assert w.result_page.plot.batch is w.display_batch
    assert w.result_page.plot.well == well
    config = w.display_batch.voltage_config
    samples = w.display_batch.samples[well]
    assert [s.vre for s in samples] == list(range(255, -1, -1)) + list(range(256))
    assert [config.voltage_v(samples[i].vre) for i in (0, 255, 256, -1)] == [-2.5, 2.5, 2.5, -2.5]
    peak = max(samples, key=lambda s: s.avg)
    valley = min(samples, key=lambda s: s.avg)
    assert peak in samples[:256] and valley in samples[256:]
    assert config.voltage_v(peak.vre) > config.voltage_v(valley.vre)
    exported = []
    w.export_data = exported.append
    next(b for b in w.result_page.findChildren(QPushButton) if b.text() == "Save data").click()
    assert exported == [{well}]
    next(b for b in w.result_page.findChildren(QPushButton) if b.text() == "Back").click()
    assert w.pages.currentIndex() == 4
    w.clear_plate()
    assert w.display_batch is None
    w.close()


def test_result_repeat_controls_preserve_all_cycles(qapp):
    well = Well(0, 0)
    batch = Batch("CV", "demo", {well}, CVConfig(), RGB())
    samples = [Sample(well, cycle, 2, 1, -0.2, 42, "raw") for cycle in (1, 2, 3)]
    batch.samples[well] = samples
    page = ResultPage()
    page.set_batch(batch, well)
    controls = {b.text(): b for b in page.findChildren(QPushButton)}
    for _ in range(5):
        controls["−"].click()
    assert page.plot.visible_cycles == 1
    for _ in range(5):
        controls["+"].click()
    assert page.plot.visible_cycles == 3
    assert page.counter.text() == "3 / 3"
    assert batch.samples[well] is samples and len(samples) == 3
    page.close()


def test_cv_reference_fields_keep_command_and_profile_values(qapp, tmp_path, monkeypatch):
    w = MainWindow(tmp_path / "data")
    w.choose_mode("CV")
    assert all(not field.isEnabled() for field in w.cv_legacy_fields)
    w.slope.setCurrentIndex(w.slope.findData(20))
    w.upper.setValue(1)
    w.lower.setValue(-1)
    w.resolution.setCurrentText("512")
    assert w.slope.currentText() == "20.000"
    assert w.cv_config().command == "APPCFG_RST 20 1000 -1000 512"
    profile = tmp_path / "profile.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(profile), ""))
    w.save_profile()
    w.cv_reset_btn.click()
    assert w.cv_config() == CVConfig()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(profile), ""))
    w.load_profile()
    assert w.cv_config().command == "APPCFG_RST 20 1000 -1000 512"
    assert all(not field.isEnabled() for field in w.cv_legacy_fields)
    w.cv_next_btn.click()
    assert w.pages.currentIndex() == 3
    w.close()
