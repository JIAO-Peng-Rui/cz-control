"""Acquisition/recording continuity and explicit bounded-buffer fault policies."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
import json
from queue import Empty, Queue
import sqlite3
import time
from threading import Event
from types import SimpleNamespace

import pytest

from cz_control.gui.backend import RecordingStatus, SessionBackend, SQLiteRecorder, StatusMailbox, read_recorded_history, read_recording_summary
from cz_control.gui.runtime import BalanceSnapshot, DeviceEvent, DeviceWorker


def sample(backend,index,value=None):
    return DeviceEvent("balance","reading",BalanceSnapshot(Decimal(index if value is None else value),"g",True),
                       datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(seconds=index*.5),
                       backend.started_monotonic+index*.5)


def test_every_sample_is_recorded_even_if_gui_never_consumes_events(tmp_path):
    backend=SessionBackend(tmp_path,history_size=32,recording_queue_size=6000,commit_interval=.01)
    backend.start()
    for index in range(5000):backend.put(sample(backend,index))
    assert len(backend.history("weight_g"))==32
    assert len(backend._ui_readings)==1
    assert backend.latest("balance").payload.value==4999
    assert backend.close()
    assert backend.recorder.status.rejected==0
    assert backend.recorder.status.committed==5000
    with sqlite3.connect(backend.recorder.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]==5000
        assert connection.execute("SELECT COUNT(*) FROM trends WHERE channel='weight_g'").fetchone()[0]==5000
        assert connection.execute("SELECT COUNT(*) FROM trends WHERE channel='mass_fit_count'").fetchone()[0]==5000
        assert connection.execute("SELECT value FROM metadata WHERE key='clean_shutdown'").fetchone()[0]=='true'
        health=json.loads(connection.execute("SELECT value FROM metadata WHERE key='recording_health'").fetchone()[0])
        assert health["committed"]==5000
        assert connection.execute("SELECT elapsed_s FROM events WHERE sequence=5000").fetchone()[0]==pytest.approx(2499.5)
    # Consuming one UI snapshot does not perform any extra instrument reads.
    event=backend.get_nowait()
    assert event.kind=="reading" and event.payload.value==4999


def test_queue_overflow_is_visible_bounded_and_does_not_block_acquisition(tmp_path):
    # Delay starting the writer to simulate slow storage deterministically.
    backend=SessionBackend(tmp_path,recording_queue_size=2,history_size=3)
    for index in range(5):backend.put(sample(backend,index))
    assert backend.recorder.status.accepted==2
    assert backend.recorder.status.rejected==3
    assert backend.recorder._queue.qsize()==2
    assert backend.latest("balance").payload.value==4
    assert len(backend.history("weight_g"))==3
    assert backend.get_nowait().kind=="recording_fault"
    assert backend.get_nowait().payload.value==4
    backend.start();backend.close()
    with sqlite3.connect(backend.recorder.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]==2
        health=json.loads(connection.execute("SELECT value FROM metadata WHERE key='recording_health'").fetchone()[0])
        assert health["rejected"]==3 and health["fault"]


def test_storage_failure_never_stops_shared_latest_readings(tmp_path):
    def unavailable(*args,**kwargs):raise OSError("disk unavailable")
    backend=SessionBackend(tmp_path,recorder_factory=partial(SQLiteRecorder,connect=unavailable))
    backend.start()
    backend.put(sample(backend,1))
    assert backend.latest("balance").payload.value==1
    assert "disk unavailable" in backend.fault
    assert backend.recorder.status.rejected==1
    assert backend.get_nowait().kind=="recording_fault"
    backend.close()


def test_lossless_payload_serialization_and_canonical_plot_units(tmp_path):
    backend=SessionBackend(tmp_path,commit_interval=.01);backend.start()
    event=sample(backend,0)
    event=DeviceEvent(event.device,event.kind,BalanceSnapshot(Decimal("1.234567890123456789"),"mg",True),
                      event.received_at,event.monotonic_s)
    backend.put(event)
    payload={"label":"tare","result":{"previous":Decimal("123.456")}}
    backend.put(DeviceEvent.now("balance","command",payload))
    payload["result"]["previous"]=Decimal(999)
    backend.close()
    assert backend.history("weight_g")[0][1]==pytest.approx(.001234567890123456789)
    with sqlite3.connect(backend.recorder.path) as connection:
        rows=connection.execute("SELECT payload_json FROM events ORDER BY sequence").fetchall()
        assert json.loads(rows[0][0])["value"]=="1.234567890123456789"
        assert json.loads(rows[1][0])["result"]["previous"]=="123.456"


def test_history_is_bounded_and_preserves_spikes_dips_and_endpoints(tmp_path):
    backend=SessionBackend(tmp_path,recording_queue_size=2000);backend.start()
    for i in range(1000):backend.put(sample(backend,i,777 if i==222 else -555 if i==777 else i%7))
    backend.close()
    points=read_recorded_history(backend.recorder.path,"weight_g",max_points=40)
    assert len(points)<=40
    assert points==tuple(sorted(points))
    assert (111.,777.) in points and (388.5,-555.) in points
    assert points[0][0]==0 and points[-1][0]==499.5
    recent=read_recorded_history(backend.recorder.path,"weight_g",start_s=400,max_points=12)
    assert len(recent)<=12 and all(t>=400 for t,_value in recent)


def test_recorded_range_uses_acquisition_time_when_workers_publish_out_of_order(tmp_path):
    backend=SessionBackend(tmp_path);backend.start()
    for index in (0,10,5):backend.put(sample(backend,index))
    backend.close()
    assert read_recording_summary(backend.recorder.path)["end_s"]==pytest.approx(5)
    assert read_recorded_history(backend.recorder.path,"weight_g")[-1]==pytest.approx((5,10))


@pytest.mark.parametrize("device,label",[("translation","stop"),("rotation","safe stop"),("generator","hold ramp")])
def test_dashboard_routes_stop_and_hold_to_priority_path(device,label):
    from cz_control.gui.app import ControlDashboard
    calls=[]
    app=SimpleNamespace(workers={device:SimpleNamespace(submit=lambda *args,**kw:calls.append(kw))},
                        _log=lambda *args,**kwargs:None)
    assert ControlDashboard._submit(app,device,label,lambda device:None)
    assert calls==[{"always_run":True}]


def test_stalled_gui_does_not_expand_memory_over_ten_days_of_simulated_timestamps(tmp_path):
    class CountingRecorder:
        def __init__(self,path,metadata,**kwargs):self.path=path;self.count=0
        def put(self,record):self.count+=1
        @property
        def status(self):return RecordingStatus(self.path,self.count,self.count,0,"",True)
    backend=SessionBackend(tmp_path,history_size=16,recorder_factory=CountingRecorder)
    for index in range(86401):
        event=sample(backend,index)
        event=DeviceEvent(event.device,event.kind,event.payload,event.received_at,backend.started_monotonic+index*10)
        backend.put(event)
    assert backend.history("weight_g")[-1][0]==pytest.approx(864000)
    assert len(backend.history("weight_g"))==16
    assert len(backend._latest)==len(backend._ui_readings)==1
    assert backend.recorder.count==86401


def test_repeat_status_and_background_progress_use_bounded_latest_slots(tmp_path):
    backend=SessionBackend(tmp_path,notification_size=2,recording_queue_size=100)
    for index in range(50):backend.put(DeviceEvent.now("rotation","error",RuntimeError(str(index))))
    assert len(backend._ui_states)==1
    assert str(backend.get_nowait().payload)=="49"
    mailbox=StatusMailbox()
    for i in range(5000):mailbox.put(DeviceEvent.now("system","device_scan_progress",str(i)))
    assert mailbox.get_nowait().payload=="4999"
    with pytest.raises(Empty):mailbox.get_nowait()
    backend.start();backend.close()


def test_disconnect_does_not_repaint_an_older_unconsumed_reading_as_live(tmp_path):
    backend=SessionBackend(tmp_path)
    backend.put(sample(backend,1));backend.put(DeviceEvent.now("balance","state","disconnected"))
    event=backend.get_nowait()
    assert event.kind=="state"
    with pytest.raises(Empty):backend.get_nowait()
    backend.start();backend.close()


def test_normal_command_queue_is_bounded_and_stop_has_separate_priority():
    entered,release,stopped=Event(),Event(),Event()
    calls=[]
    def poll(device):
        entered.set();assert release.wait(2);return "reading"
    worker=DeviceWorker("test",object(),poll,Queue(),interval_seconds=10)
    worker.start();assert entered.wait(2)
    try:
        for i in range(64):worker.submit(f"normal {i}",lambda device:calls.append("normal"))
        with pytest.raises(RuntimeError,match="queue is full"):worker.submit("overflow",lambda device:None)
        def stop(device):
            calls.append("stop");worker._stop.set();stopped.set()
        worker.submit("stop",stop,always_run=True)
        release.set();assert stopped.wait(2)
    finally:release.set();worker.stop()
    assert calls==["stop"]


def test_failure_during_commit_is_reported_and_transaction_is_rolled_back(tmp_path):
    class FailedCommit:
        def __init__(self,*args,**kwargs):self.connection=sqlite3.connect(*args,**kwargs);self.count=0
        def __getattr__(self,name):return getattr(self.connection,name)
        def commit(self):
            self.count+=1
            if self.count>1:raise OSError("injected write failure")
            self.connection.commit()
    backend=SessionBackend(tmp_path,recorder_factory=partial(SQLiteRecorder,connect=FailedCommit))
    backend.start()
    for i in range(10):backend.put(sample(backend,i))
    backend.close()
    assert "injected write failure" in backend.fault
    assert backend.recorder.status.committed==0
    assert backend.latest("balance").payload.value==9
    with sqlite3.connect(backend.recorder.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]==0
        assert connection.execute("SELECT value FROM metadata WHERE key='clean_shutdown'").fetchone()[0]=='false'


@pytest.mark.parametrize("snapshot",[BalanceSnapshot(Decimal("NaN"),"g",True),BalanceSnapshot(Decimal(2),"unknown",True)])
def test_bad_reading_is_archived_and_flagged_without_replacing_last_valid_measurement(tmp_path,snapshot):
    backend=SessionBackend(tmp_path);backend.start()
    backend.put(sample(backend,1))
    event=sample(backend,2)
    backend.put(DeviceEvent(event.device,event.kind,snapshot,event.received_at,event.monotonic_s))
    assert backend.latest("balance").payload.value==1
    assert backend.device_state("balance").kind=="error"
    assert backend.get_nowait().kind=="error"
    assert len(backend.history("weight_g"))==1
    backend.close()
    with sqlite3.connect(backend.recorder.path) as connection:
        payload=json.loads(connection.execute("SELECT payload_json FROM events WHERE sequence=2").fetchone()[0])
        assert payload["_quality_error"]
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]==2


def test_shutdown_flushes_command_parameters_and_operator_events(tmp_path):
    from cz_control.gui.app import ControlDashboard
    backend=SessionBackend(tmp_path,simulation=False,metadata={"host":"offline-test"});backend.start()
    requests=[]
    app=SimpleNamespace(events=backend,workers={"generator":SimpleNamespace(submit=lambda *args,**kw:requests.append(args))},
                        _log=lambda *args,**kwargs:None)
    ControlDashboard._submit(app,"generator","start ramp",lambda runtime:None,
                             parameters={"target_percent":Decimal("1.2"),"slope_percent_per_hour":Decimal("0.5")})
    backend.close()
    with sqlite3.connect(backend.recorder.path) as connection:
        kind,payload=connection.execute("SELECT kind,payload_json FROM events").fetchone()
        assert kind=="command_intent"
        assert json.loads(payload)["parameters"]=={"target_percent":"1.2","slope_percent_per_hour":"0.5"}
    assert len(requests)==1


def test_reading_after_close_reports_recording_fault_instead_of_silent_loss(tmp_path):
    backend=SessionBackend(tmp_path);backend.start();backend.close()
    backend.put(sample(backend,1))
    assert "after recording was closed" in backend.fault
    assert backend.recorder.status.rejected==1


def test_ui_event_overflow_does_not_get_misreported_as_lost_disk_records(tmp_path):
    backend=SessionBackend(tmp_path,notification_size=1);backend.start()
    backend.put(DeviceEvent.now("generator","command",{"label":"first"}))
    backend.put(DeviceEvent.now("generator","command",{"label":"second"}))
    assert backend.get_nowait().kind=="backend_fault"
    backend.close()
    assert backend.recorder.status.rejected==0
    assert backend.recorder.status.committed==2


@pytest.mark.parametrize("edition", ["original", "apple"])
def test_shared_backend_drives_views_without_duplicate_sampling_or_hidden_plot_work(tmp_path, edition):
    from cz_control.devices.generator import SimulatedTruHeatGenerator
    from cz_control.gui.app import ControlDashboard
    from cz_control.gui.runtime import GeneratorRuntime, TimeSeries
    backend=SessionBackend(tmp_path,history_size=32,commit_interval=.01);backend.start()
    class View:
        def grid(self):pass
        def grid_remove(self):pass
        def configure(self,**kwargs):pass
    clock=SimpleNamespace(now=0.)
    runtime=GeneratorRuntime(SimulatedTruHeatGenerator(max_power_percent=Decimal(2)),monotonic=lambda:clock.now)
    runtime.start_ramp("1","3600")
    finished=Event();balance=SimpleNamespace(count=0)
    def poll_generator(device):
        value=device.poll()
        if not value.ramp_active:finished.set()
        return value
    def poll_balance(device):
        device.count+=1
        return BalanceSnapshot(Decimal(device.count),"g",True)
    workers={"generator":DeviceWorker("generator",runtime,poll_generator,backend,interval_seconds=.005),
             "balance":DeviceWorker("balance",balance,poll_balance,backend,interval_seconds=.005)}
    painted=[]
    app=SimpleNamespace(events=backend,_discovery_events=StatusMailbox(),_closing=False,_step_permit=None,
        simulation=True,_latest={},_workspace_mode="materials",_plot_pending=False,workers=workers,
        _setup_workspace_widgets=[View()],growth_workspace=View(),materials_workspace=View(),
        setup_workspace_button=View(),growth_workspace_button=View(),materials_workspace_button=View(),
        started_at=backend.started_monotonic,_set_status=lambda *args:None,_log=lambda *args,**kwargs:None,
        after=lambda *args:None,balance_dial=SimpleNamespace(set_reading=lambda *args:None),
        process_chart=SimpleNamespace(set_series=lambda *series:painted.append(series)),
        _power_actual=TimeSeries(32),_power_setpoint=TimeSeries(32),_weight=TimeSeries(32))
    navigate=ControlDashboard._switch_workspace
    if edition == "apple":
        from cz_control.gui.apple_shell import AppleControlDashboard
        preview=AppleControlDashboard.__new__(AppleControlDashboard)
        preview.__dict__.update(app.__dict__)
        preview.tk=SimpleNamespace()
        preview._workspace_title=SimpleNamespace(set=lambda value:None)
        preview._workspace_subtitle=SimpleNamespace(set=lambda value:None)
        app=preview
        navigate=AppleControlDashboard._switch_workspace
    for name in ("generator_target_metric","generator_setpoint_metric","generator_actual_metric",
                 "generator_detail","balance_metric","balance_detail"):
        setattr(app,name,SimpleNamespace(set=lambda value:None))
    app._display_reading=lambda device,snapshot:ControlDashboard._display_reading(app,device,snapshot)
    app._redraw_process_chart=lambda:ControlDashboard._redraw_process_chart(app)
    app._handle_event=lambda event:ControlDashboard._handle_event(app,event)
    app._drain_events=lambda:ControlDashboard._drain_events(app)
    for worker in workers.values():worker.start()
    try:
        for index,mode in enumerate(("materials","growth","materials","growth"),1):
            navigate(app,mode)
            clock.now=index*.3
            ControlDashboard._drain_events(app)
            ControlDashboard._paint_process_chart(app)
        assert not painted
        assert finished.wait(2)
        # Publication follows the simulated poll callback setting finished.
        deadline=time.monotonic()+2
        while backend.latest("generator") is None or backend.latest("generator").payload.ramp_active:
            assert time.monotonic()<deadline
            Event().wait(.001)
        ControlDashboard._drain_events(app)
        navigate(app,"setup")
        ControlDashboard._paint_process_chart(app)
        assert painted[-1][0][1]==backend.history("power_setpoint")
        assert painted[-1][1][0]==backend.history("weight_g")
        assert app._weight.points()==() # The view did not maintain a second acquired history.
        assert app.events is backend
    finally:
        for worker in workers.values():worker.stop()
        backend.close()
    with sqlite3.connect(backend.recorder.path) as connection:
        count=connection.execute("SELECT COUNT(*) FROM events WHERE device='balance' AND kind='reading'").fetchone()[0]
        assert count==balance.count
        assert count>0
    assert backend.recorder.status.rejected==0
