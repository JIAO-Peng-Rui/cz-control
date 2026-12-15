"""Use the normal worker path to exercise 51950 with no physical generator."""

from contextlib import closing
from decimal import Decimal
import json
import sqlite3
from types import SimpleNamespace

import pytest

from cz_control.devices.generator import FaultSummary, OperatingState, RegulationMode, SimulatedTruHeatGenerator
from cz_control.gui.alignment_safety import AlignmentGuard
from cz_control.gui.backend import SessionBackend
from cz_control.gui.generator_controls import cooling_trip_message, generator_summary
from cz_control.gui.runtime import DeviceEvent, DeviceWorker
from cz_control.gui.udc_runtime import UdcGeneratorRuntime


class Plant(SimulatedTruHeatGenerator):
    fault = (0, 0, 0)
    stops = 0
    starts = 0

    def read_fault_summary(self):
        return FaultSummary.now(*self.fault)

    def enable_output(self, **kwargs):
        self.starts += 1
        super().enable_output(**kwargs)

    def disable_output(self):
        self.stops += 1
        super().disable_output()


def test_trip_persists_once_before_readback_failure_without_an_open_view(tmp_path, monkeypatch):
    g = Plant(regulation_mode=RegulationMode.UDC)
    clock = SimpleNamespace(now=0)
    runtime = UdcGeneratorRuntime(g, monotonic=lambda: clock.now)
    session = SessionBackend(tmp_path, temporary=False, monotonic=lambda: clock.now)
    worker = DeviceWorker("generator", runtime, lambda r: r.poll(), session, interval_seconds=1)
    session.start()
    try:
        runtime.enable_output()
        runtime.start_ramp(4, 3600)
        clock.now = 1
        previous = runtime.poll()
        worker._publish_reading(previous)
        before = list(g.commanded_raw_values)
        g.fault = (1, 519, 50)
        clock.now = 2
        with monkeypatch.context() as patch:
            def lost_read():
                assert g.operating_state is OperatingState.OFF
                raise TimeoutError("read timed out")
            patch.setattr(g, "read_actual_current_percent", lost_read)
            with pytest.raises(TimeoutError):
                runtime.poll()
        trip = session.device_state("generator")
        assert trip.kind == "cooling_trip"
        assert "working 1.000%" in cooling_trip_message(trip.payload)
        assert trip.payload["previous"] is previous
        assert AlignmentGuard().observe("generator", trip.kind, trip.payload) == "generator_fault"
        assert "51950" in generator_summary(session.latest("generator"), trip, 2, configured=True)[0]
        for i in range(3, 6):
            clock.now = i
            worker._publish_reading(runtime.poll())
        g.fault = (0, 0, 0)
        clock.now = 6
        cleared = runtime.poll()
        assert cleared.cooling_review_required and cleared.output_interlock
        assert cleared.operating_state is OperatingState.OFF and not cleared.ramp_active
        assert g.stops == g.starts == 1 and g.commanded_raw_values == before
        event = DeviceEvent.now("generator", "reading", cleared)
        assert "REVIEW 51950" in generator_summary(event, event, event.monotonic_s, configured=True)[0]
        with pytest.raises(ValueError):
            runtime.start_ramp(4, 3600)
        runtime.disable_output()
        runtime.enable_output()
        assert not runtime.poll().cooling_review_required
        assert g.read_power_setpoint_percent().raw == 0
    finally:
        runtime.shutdown()
        session.close()
    assert not session.fault
    with closing(sqlite3.connect(session.recorder.path)) as db:
        rows = db.execute("SELECT payload_json FROM events WHERE kind='cooling_trip'").fetchall()
    assert len(rows) == 1
    saved = json.loads(rows[0][0])
    assert saved["previous"]["selected_mode"] == "UDC"
    assert saved["previous"]["setpoint_percent"] == str(previous.setpoint_percent)
    assert saved["target_percent"] == "4" and Decimal(saved["working_percent"]) == 1
    assert saved["ramping"] and saved["slope_percent_per_hour"] == "3600"


def test_monitor_only_observes_output_loss_without_writes_or_stale_replay():
    g = Plant(regulation_mode=RegulationMode.UDC, operating_state=OperatingState.ON)
    g.settings = SimpleNamespace(output_changes_enabled=False, writes_enabled=False)
    clock = SimpleNamespace(now=0)
    runtime = UdcGeneratorRuntime(g, monotonic=lambda: clock.now)
    trips = []
    runtime.on_cooling_trip = trips.append
    runtime.poll()
    clock.now = 10
    g.operating_state = OperatingState.OFF
    g.fault = (1, 519, 50)
    assert runtime.poll().cooling_review_required
    g.fault = (0, 0, 0)
    runtime.poll()
    g.fault = (2, 519, 50)
    runtime.poll()
    assert len(trips) == 2 and all(t.payload["previous"] is None for t in trips)
    assert "No recent" in cooling_trip_message(trips[0].payload)
    assert not g.stops and not g.starts and not g.commanded_raw_values


def test_fault_number_alone_does_not_identify_power_supply_flow():
    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    runtime.on_cooling_trip = lambda event: pytest.fail("unrelated fault")
    g.fault = (1, 500, 50)
    reading = runtime.poll()
    assert reading.output_interlock and not reading.cooling_review_required


def test_enable_during_an_unresolved_cooling_fault_is_rejected_even_at_zero():
    g = Plant(regulation_mode=RegulationMode.UDC)
    runtime = UdcGeneratorRuntime(g)
    runtime.enable_output()
    g.fault = (1, 519, 50)
    assert runtime.poll().cooling_review_required
    with pytest.raises(ValueError, match="Cooling review"):
        runtime.enable_output()
    assert g.starts == 1 and g.operating_state is OperatingState.OFF
