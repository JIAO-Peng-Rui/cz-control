from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from queue import Queue
import time

import pytest
from cz_control.devices.generator import SimulatedTruHeatGenerator, RegulationMode, OperatingState, PowerReading
from cz_control.gui.udc_runtime import UdcGeneratorRuntime, LoadMonitor
from cz_control.gui.runtime import DeviceWorker
from cz_control.gui.generator_controls import percent_target

class Clock:
    now = 0.
    def __call__(self):return self.now


def plant(maximum=100):
    g=SimulatedTruHeatGenerator(regulation_mode=RegulationMode.UDC)
    t=Clock()
    r=UdcGeneratorRuntime(g, maximum_power=100,maximum_voltage=maximum,monotonic=t)
    r.enable_output()
    return g,t,r


def test_power_ramp_is_not_a_voltage_ramp_and_tracks_the_product():
    g,t,r=plant()
    r.start_ramp(10,3600)
    seen=[]
    for i in range(1,151):
        t.now=i
        seen.append(r.poll())
    assert seen[4].working_power_percent == 5
    assert seen[9].working_power_percent == D("8.20")  # legacy fine approach near target
    assert seen[-1].working_power_percent == 10
    assert abs(seen[-1].calculated_power_percent-D(10)) < D('.03')
    assert 39 < seen[-1].setpoint_percent < 41
    assert seen[-1].selected_mode is RegulationMode.UDC
    assert not seen[-1].ramp_active


def test_hold_stops_ramp_but_keeps_power_feedback_running():
    g,t,r=plant()
    r.start_ramp(10,3600)
    for i in range(1,6):t.now=i;r.poll()
    r.cancel_ramp()
    held=r._working
    before=g.read_power_setpoint_percent().percent
    g.load_factor=D('.3')
    for i in range(6,106):t.now=i;s=r.poll()
    assert not s.ramp_active and s.working_power_percent == held
    assert s.setpoint_percent > before
    assert abs(s.calculated_power_percent-held) < D('.03')


def test_ceiling_and_quantization_never_exceed_voltage_limit():
    g,t,r=plant(D('5'))
    r.start_ramp(10,3600)
    for i in range(1,30):t.now=i;s=r.poll()
    assert s.setpoint_percent <= 5
    assert s.control_note and g.operating_state is OperatingState.ON


def test_interrupted_loop_trips_and_does_not_resume():
    g,t,r=plant()
    r.start_ramp(5,3600)
    t.now=1;r.poll()
    t.now=10;s=r.poll()
    assert s.output_interlock and s.operating_state is OperatingState.OFF
    for i in range(11,15):t.now=i;assert r.poll().output_interlock
    with pytest.raises(ValueError):r.start_ramp(5,10)
    r.start_ramp(0,10)  # explicit zero while OFF; never enables
    assert g.read_power_setpoint_percent().raw==0
    assert g.operating_state is OperatingState.OFF
    r.enable_output()
    assert not r.poll().output_interlock


def test_stale_feedback_trips_before_any_increase(monkeypatch):
    g,t,r=plant();r.start_ramp(5,3600)
    n=len(g.commanded_raw_values)
    monkeypatch.setattr(g,'read_actual_current_percent',lambda:PowerReading(D(2),20,datetime.now(timezone.utc)-timedelta(seconds=30)))
    t.now=1
    with pytest.raises(ValueError,match='Stale'):r.poll()
    assert len(g.commanded_raw_values)==n
    assert g.operating_state is OperatingState.OFF


def test_recorder_fault_trips_without_reenable():
    g,t,r=plant();r.start_ramp(5,3600)
    r.recording_health=lambda:'disk full'
    t.now=1;s=r.poll()
    assert 'Recording fault' in s.output_interlock
    assert not s.switching_on


def test_load_warning_is_sustained_frozen_and_has_hysteresis():
    m=LoadMonitor(30)
    for t in range(7):m.update(t,D(40),D(25),on=True,settled=True)
    assert m.reference==D('.625')
    m.update(7,D(40),D(10),on=True,settled=True)
    assert not m.warning
    m.update(8,D(40),D(25),on=True,settled=True)
    for t in range(9,14):m.update(t,D(40),D(10),on=True,settled=True)
    assert m.warning and m.reference==D('.625')
    m.update(14,D(40),D(25),on=True,settled=True)
    assert not m.warning
    m.update(15,D(0),D(0),on=False,settled=True)
    assert m.reference is None


def test_load_warning_does_not_change_controller_or_output():
    g,t,r=plant();r.start_ramp(10,3600)
    for i in range(1,151):t.now=i;r.poll()
    ref=r.load.reference
    assert ref is not None
    g.load_factor=D('.35')
    for i in range(151,170):t.now=i;s=r.poll()
    assert s.load_warning and not s.output_interlock
    assert g.operating_state is OperatingState.ON and s.ramp_target_percent==10


def test_off_zeroes_stored_voltage_and_cancels_both_loops():
    g,t,r=plant();r.start_ramp(5,3600)
    t.now=1;r.poll();r.disable_output()
    s=r.poll()
    assert s.operating_state is OperatingState.OFF
    assert s.setpoint_percent==0 and not s.ramp_active and not r._active


def test_percent_input_allows_fractional_percent_with_explicit_ceiling():
    assert percent_target('.02',5)==D('.02')
    for bad in ['NaN','Infinity','-1','6','']:
        with pytest.raises(ValueError):percent_target(bad,5)


def test_feedback_and_recording_continue_without_view_consumption(tmp_path):
    g=SimulatedTruHeatGenerator(regulation_mode=RegulationMode.UDC)
    r=UdcGeneratorRuntime(g,maximum_power=100,maximum_voltage=100)
    from cz_control.gui.backend import SessionBackend
    events=SessionBackend(tmp_path,simulation=True,temporary=False,commit_interval=.01)
    events.start()
    w=DeviceWorker('generator',r,lambda x:x.poll(),events,interval_seconds=.02,shutdown=lambda x:x.shutdown())
    r.enable_output();r.start_ramp(2,3600)
    w.start()
    try:
        deadline=time.monotonic()+2
        while g.read_power_setpoint_percent().raw==0 and time.monotonic()<deadline:
            time.sleep(.02)  # no panel, workspace or event consumer
        assert g.read_power_setpoint_percent().raw>0
        assert events.latest("generator") is not None
        assert events.history("generator_voltage")
        assert not events.fault
    finally:
        w.stop()
        events.close()
    assert g.operating_state is OperatingState.OFF


def test_serial_udc_write_uses_voltage_ceiling_and_verifies_mode_and_readback(monkeypatch):
    from cz_control.devices.generator import SerialTruHeatGenerator, GeneratorSerialSettings
    from cz_control.devices.generator import serial_generator as module
    from cz_control.devices.generator.protocol import encode_frame
    class FakeSerial:
        def __init__(self,data):self.data=bytearray(data);self.writes=[];self.is_open=True
        def reset_input_buffer(self):pass
        def reset_output_buffer(self):pass
        def write(self,data):self.writes.append(data)
        def flush(self):pass
        def read(self,n):result=bytes(self.data[:n]);del self.data[:n];return result
        def close(self):self.is_open=False
    raw=1638  # 40%, not a 10% power request
    fake=FakeSerial(encode_frame(0x4D,0)+encode_frame(0x06)+encode_frame(0x43,raw))
    monkeypatch.setattr(module.serial,'Serial',lambda **kw:fake)
    g=SerialTruHeatGenerator(GeneratorSerialSettings(port='TEST',writes_enabled=True,
        max_power_percent=5,max_voltage_percent=50,trials=1))
    assert g.set_voltage_setpoint_percent(40).raw==raw
    assert fake.writes==[encode_frame(0xCD),encode_frame(0x43,raw),encode_frame(0xC3)]
    with pytest.raises(ValueError,match='ceiling'):g.set_voltage_setpoint_percent(51)


def test_serial_voltage_current_feedback_have_independent_per_mille_scale(monkeypatch):
    from cz_control.devices.generator import SerialTruHeatGenerator, GeneratorSerialSettings
    from cz_control.devices.generator import serial_generator as module
    from cz_control.devices.generator.protocol import encode_frame
    class FakeSerial:
        def __init__(self,data):self.data=bytearray(data);self.writes=[];self.is_open=True
        def reset_input_buffer(self):pass
        def reset_output_buffer(self):pass
        def write(self,data):self.writes.append(data)
        def flush(self):pass
        def read(self,n):result=bytes(self.data[:n]);del self.data[:n];return result
        def close(self):self.is_open=False
    fake=FakeSerial(encode_frame(0x67,401)+encode_frame(0x68,254))
    monkeypatch.setattr(module.serial,'Serial',lambda **kw:fake)
    g=SerialTruHeatGenerator(GeneratorSerialSettings(port='TEST',trials=1))
    assert g.read_actual_voltage_percent().percent==D('40.1')
    assert g.read_actual_current_percent().percent==D('25.4')
    assert fake.writes==[encode_frame(0xE7),encode_frame(0xE8)]


def test_current_collapse_is_a_warning_not_an_unavailable_ratio():
    m=LoadMonitor(30)
    for t in range(7):m.update(t,D(40),D(25),on=True,settled=True)
    for t in range(7,12):m.update(t,D(40),D(0),on=True,settled=False)
    assert m.change == -100 and m.warning


def test_apple_workspace_navigation_preserves_udc_reference_and_recording(tmp_path):
    from test_workspace_continuity import dashboard
    from cz_control.gui.apple_shell import AppleControlDashboard
    from cz_control.gui.backend import SessionBackend
    from cz_control.gui.runtime import DeviceEvent
    g,t,r=plant()
    b=SessionBackend(tmp_path,simulation=True,temporary=False,monotonic=t,commit_interval=.01)
    b.start()
    app=dashboard(AppleControlDashboard);app.workers={'generator':r};app.events=b
    app._display_reading=lambda device,snapshot:None  # presentation stub, real session/runtime below
    original=app.workers
    try:
        r.start_ramp(5,3600)
        for i in range(1,151):
            t.now=i
            AppleControlDashboard._switch_workspace(app,('setup','growth','materials')[i%3])
            b.put(DeviceEvent('generator','reading',r.poll(),datetime.now(timezone.utc),t.now))
            assert app.workers is original and app.workers['generator'] is r
        baseline=r.load.reference
        assert baseline is not None
        for i in range(151,160):
            t.now=i;AppleControlDashboard._switch_workspace(app,'growth')
            b.put(DeviceEvent('generator','reading',r.poll(),datetime.now(timezone.utc),t.now))
            assert r.load.reference==baseline
        assert len(b.history('generator_voltage'))==159 and not b.fault
    finally:r.shutdown();b.close()
    assert b.recorder.status.committed>=159


def test_readonly_udc_monitor_never_takes_control_or_sends_off():
    from types import SimpleNamespace
    g=SimulatedTruHeatGenerator(regulation_mode=RegulationMode.UDC,operating_state=OperatingState.ON,initial_percent=20)
    g.settings=SimpleNamespace(writes_enabled=False,output_changes_enabled=False)
    r=UdcGeneratorRuntime(g,maximum_power=100,maximum_voltage=50)
    for _ in range(5):r.poll()
    r.shutdown()
    assert not g.commanded_raw_values and g.operating_state is OperatingState.ON
