"""Shared acquisition history and durable recording, independent of all views.

Publish once from each device worker. UI readings are coalesced; disk records
are not. Every queue has an explicit bound and an observable failure policy.
"""

from collections import OrderedDict, deque
from contextlib import closing
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
import json
import math
from pathlib import Path
from queue import Empty, Full, Queue
import sqlite3
from threading import Condition, Event, Lock, RLock, Thread
import time
from uuid import uuid4
from tempfile import TemporaryDirectory
from cz_control.application_paths import recording_directory
from cz_control.growth_estimation import (ESTIMATE_STATUS_CODES, PLANNED_GROWTH_SAMPLING,
    GrowthSamplingSettings, RollingMassEstimator, mass_in_grams)

from .alignment_safety import AlignmentGuard, RETREAT_TOLERANCE_MM
from .runtime import BalanceSnapshot, DeviceEvent, GeneratorSnapshot, RotationSnapshot, TranslationSnapshot


def default_recording_directory():
    return recording_directory()


def json_value(value):
    if isinstance(value, Enum):return value.name
    if isinstance(value, Decimal):return str(value)
    if isinstance(value, datetime):return value.isoformat()
    if isinstance(value, BaseException):return {"type":type(value).__name__,"message":str(value)}
    if is_dataclass(value):return {field.name:json_value(getattr(value,field.name)) for field in fields(value)}
    if isinstance(value,dict):return {str(key):json_value(item) for key,item in value.items()}
    if isinstance(value,(list,tuple)):return [json_value(item) for item in value]
    if value is None or isinstance(value,(str,int,float,bool)):return value
    return repr(value)[:2000]


def trend_values(event):
    snapshot=event.payload
    values={}
    if event.kind!="reading":return values
    if isinstance(snapshot,GeneratorSnapshot):
        values={key:value for key,value in (("power_actual",snapshot.actual_control_power_percent),
                ("power_setpoint",snapshot.working_control_power_percent),
                ("power_target",snapshot.target_power_percent)) if value is not None}
        if snapshot.voltage_percent is not None:
            values["generator_voltage"]=snapshot.voltage_percent
        values["generator_pdc"]=snapshot.actual_power_percent
        if snapshot.selected_mode.name=="UDC":values["generator_udc_setpoint"]=snapshot.setpoint_percent
        if snapshot.current_percent is not None:values["generator_current"]=snapshot.current_percent
        if snapshot.load_ratio is not None:values["generator_load_ratio"]=snapshot.load_ratio
        if snapshot.load_change_percent is not None:values["generator_load_change"]=snapshot.load_change_percent
    elif isinstance(snapshot,BalanceSnapshot):
        scale={"g":1.,"kg":1000.,"mg":.001,"ug":.000001,"µg":.000001}.get(snapshot.unit)
        if scale is None:raise ValueError(f"Unsupported balance unit: {snapshot.unit}")
        values={"weight_g":float(snapshot.value)*scale}
    elif isinstance(snapshot,RotationSnapshot):values={"rotation_rpm":snapshot.actual_rpm}
    elif isinstance(snapshot,TranslationSnapshot):values={"position_mm":snapshot.position_mm}
    result={key:float(value) for key,value in values.items()}
    if not all(math.isfinite(value) for value in result.values()):raise ValueError("Non-finite measurement")
    return result


@dataclass(frozen=True)
class RecordingStatus:
    path: Path
    accepted: int
    committed: int
    rejected: int
    fault: str
    running: bool


@dataclass(frozen=True)
class Record:
    sequence: int
    utc: str
    monotonic_s: float
    elapsed_s: float
    device: str
    kind: str
    payload: str
    trends: tuple
    receipt: object = None


class CommitReceipt:
    """A journal operation succeeds only after the writer commits its record."""
    def __init__(self):
        self.done=Event();self.error=None

    def finish(self,error=None):
        self.error=error;self.done.set()


class StatusMailbox:
    """Bounded background-operation notifications; progress uses latest-only slots."""
    def __init__(self):
        self._condition=Condition()
        self._queue=deque(maxlen=512)
        self._progress=OrderedDict()
        self._fault=None

    def put(self,event):
        with self._condition:
            if event.kind.endswith("progress"):
                key=(event.device,event.kind)
                if key not in self._progress and len(self._progress)>=16:
                    self._fault=DeviceEvent.now("system","error",RuntimeError("Background progress queue full"))
                else:self._progress[key]=event
            elif len(self._queue)==self._queue.maxlen:
                self._fault=DeviceEvent.now("system","error",RuntimeError("Background notification queue full"))
            else:self._queue.append(event)
            self._condition.notify()

    def _pop(self):
        if self._fault is not None:
            event,self._fault=self._fault,None
            return event
        if self._progress:return self._progress.popitem(last=False)[1]
        if self._queue:return self._queue.popleft()
        raise Empty

    def get_nowait(self):
        with self._condition:return self._pop()

    def get(self,timeout=None):
        deadline=None if timeout is None else time.monotonic()+timeout
        with self._condition:
            while True:
                try:return self._pop()
                except Empty:
                    remaining=None if deadline is None else deadline-time.monotonic()
                    if remaining is not None and remaining<=0:raise
                    self._condition.wait(remaining)


class SQLiteRecorder:
    def __init__(self,path,metadata,*,queue_size=5000,commit_interval=1.,connect=sqlite3.connect):
        if queue_size<1 or commit_interval<=0:raise ValueError("Recording queue and commit interval must be positive")
        self.path=Path(path)
        self.metadata=metadata
        self._queue=Queue(maxsize=queue_size)
        self._commit_interval=commit_interval
        self._connect=connect
        self._lock=Lock()
        self._accepted=self._committed=self._rejected=0
        self._fault=""
        self._failed=False
        self._stop=Event();self._ready=Event()
        self._thread=None

    @property
    def status(self):
        with self._lock:
            return RecordingStatus(self.path,self._accepted,self._committed,self._rejected,self._fault,
                                   self._thread is not None and self._thread.is_alive())

    def start(self):
        with self._lock:
            if self._thread is not None:return
            self._thread=Thread(target=self._run,name="cz-recorder",daemon=True)
            thread=self._thread
        thread.start()
        if not self._ready.wait(5):self.report_fault("Recording database is taking too long to open")

    def report_fault(self,message,*,rejected=False,terminal=False):
        with self._lock:
            if not self._fault:self._fault=str(message)
            if rejected:self._rejected+=1
            if terminal:self._failed=True

    def put(self,record):
        with self._lock:
            if self._failed or self._stop.is_set():
                self._rejected+=1
                return False
            try:self._queue.put_nowait(record)
            except Full:
                self._rejected+=1
                if not self._fault:self._fault="Recording backlog full: some records were not saved"
                return False
            self._accepted+=1
            return True

    def close(self,timeout=15.):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            if self._thread.is_alive():self.report_fault("Recording flush did not finish before the shutdown timeout")
        return not self.status.running

    def _health(self,connection,pending=0):
        status=self.status
        connection.execute("INSERT OR REPLACE INTO metadata VALUES ('recording_health',?)",
            (json.dumps(dict(accepted=status.accepted,committed=status.committed+pending,rejected=status.rejected,fault=status.fault)),))

    def _flush(self,connection,batch):
        connection.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?)",
            [(r.sequence,r.utc,r.monotonic_s,r.elapsed_s,r.device,r.kind,r.payload) for r in batch])
        connection.executemany("INSERT INTO trends VALUES (?,?,?,?)",
            [(r.sequence,r.elapsed_s,channel,value) for r in batch for channel,value in r.trends])
        self._health(connection,len(batch))
        connection.commit()
        with self._lock:self._committed+=len(batch)
        for record in batch:
            if record.receipt is not None:record.receipt.finish()

    def _run(self):
        connection=None
        batch=[]
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            connection=self._connect(self.path,timeout=3)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA cache_size=-4096")
            connection.executescript("""
                CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE events (sequence INTEGER PRIMARY KEY, utc TEXT NOT NULL, monotonic_s REAL NOT NULL,
                    elapsed_s REAL NOT NULL, device TEXT NOT NULL, kind TEXT NOT NULL, payload_json TEXT NOT NULL);
                CREATE INDEX events_elapsed ON events(elapsed_s);
                CREATE INDEX events_device_kind ON events(device,kind,sequence);
                CREATE TABLE trends (sequence INTEGER NOT NULL, elapsed_s REAL NOT NULL, channel TEXT NOT NULL,
                    value REAL NOT NULL, PRIMARY KEY(sequence,channel));
                CREATE INDEX trends_range ON trends(channel,elapsed_s);
            """)
            connection.execute("INSERT INTO metadata VALUES ('session',?)",(json.dumps(json_value(self.metadata)),))
            connection.execute("INSERT INTO metadata VALUES ('clean_shutdown','false')")
            connection.commit();self._ready.set()
            deadline=time.monotonic()+self._commit_interval
            while not self._stop.is_set() or not self._queue.empty():
                try:batch.append(self._queue.get(timeout=max(.001,min(.1,deadline-time.monotonic()))))
                except Empty:pass
                if not batch and time.monotonic()>=deadline:
                    deadline=time.monotonic()+self._commit_interval
                if batch and (batch[-1].receipt is not None or len(batch)>=256 or time.monotonic()>=deadline):
                    self._flush(connection,batch);batch=[]
                    deadline=time.monotonic()+self._commit_interval
            if batch:self._flush(connection,batch)
            self._health(connection)
            connection.execute("UPDATE metadata SET value='true' WHERE key='clean_shutdown'")
            connection.commit()
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception as error:
            if connection is not None:
                try:connection.rollback()
                except Exception:pass
            self.report_fault(f"Recording stopped: {error}",terminal=True)
            for record in batch:
                if record.receipt is not None:record.receipt.finish(str(error))
            while True:
                try:record=self._queue.get_nowait()
                except Empty:break
                if record.receipt is not None:record.receipt.finish(str(error))
        finally:
            self._ready.set()
            if connection is not None:
                try:connection.close()
                except Exception as error:self.report_fault(f"Could not close recording: {error}",terminal=True)


class SessionBackend:
    """Non-blocking event sink and bounded UI mailbox with shared recent history."""
    def __init__(self,directory=None,*,simulation=True,metadata=None,history_size=900,
                 notification_size=512,recording_queue_size=5000,commit_interval=1.,monotonic=time.monotonic,
                 recorder_factory=SQLiteRecorder,temporary=None,growth_sampling=PLANNED_GROWTH_SAMPLING):
        if history_size<2 or notification_size<1:raise ValueError("Backend buffers must have positive limits")
        if not isinstance(growth_sampling,GrowthSamplingSettings):raise ValueError("Invalid growth sampling settings")
        self._mass_estimator=RollingMassEstimator(growth_sampling)
        self.started_monotonic=monotonic()
        self.started_utc=datetime.now(timezone.utc)
        self.simulation=simulation
        self.growth_demo=None
        # Monitoring is always independent. A future controller must publish
        # its ownership here before it may issue automatic power commands.
        self.regulation_active=False
        self._temporary=TemporaryDirectory(prefix="cz-demo-") if (simulation and (temporary if temporary is not None else directory is None)) else None
        self._clock=monotonic
        # The final journal check reuses the same cache validation as Apply
        # while holding the event ordering lock. No serial or database access.
        self._lock=RLock()
        self._latest={};self._states={};self._ui_readings=OrderedDict();self._ui_states=OrderedDict()
        self._latest_sequences={}
        self._reference_epochs={"balance":0,"translation":0}
        self._reference_ready_after={"balance":float("-inf"),"translation":float("-inf")}
        self._pending_references = {"balance": set(), "translation": set()}
        self._calibration_mass = deque(maxlen=history_size)
        self._shutdown_errors = {}
        self._alignment_guard = AlignmentGuard()
        self._alignment_incident = None
        self._signals=Queue(maxsize=notification_size)
        self._handoff = None  # one session transition may be in flight
        self._history_size=history_size
        self._histories={key:deque(maxlen=history_size) for key in
            ("weight_g","power_actual","power_setpoint","power_target","rotation_rpm","position_mm",
             "generator_voltage","generator_current","generator_udc_setpoint","generator_pdc",
             "generator_load_ratio","generator_load_change","mass_rate_g_h","mass_fit_status",
             "mass_fit_count","mass_fit_span_s","mass_fit_max_gap_s","mass_fit_rms_g")}
        self._sequence=0;self._closed=False;self._ui_fault="";self._last_fault=""
        self._ui_state_limit=64
        root=Path(self._temporary.name) if self._temporary is not None else Path(directory) if directory is not None else default_recording_directory()
        stamp=self.started_utc.strftime("%Y%m%dT%H%M%S")
        path=root/f"{stamp}-{'demo' if simulation else 'physical'}-{uuid4().hex[:10]}.sqlite3"
        self.session_id=uuid4().hex
        data=dict(schema=1,session_id=self.session_id,simulation=simulation,started_utc=self.started_utc.isoformat(),
                  started_monotonic=self.started_monotonic,settings=metadata or {})
        data["power_signals"]={"schema":2,
            "power_actual":"Actual power on snapshot power_basis; UDC layer: U_percent*I_percent/100; legacy PDC: PDC readback",
            "power_setpoint":"Working power: ramped power request, never UDC nominal voltage",
            "power_target":"Final power request; working power when no separate target exists",
            "generator_udc_setpoint":"Nominal voltage request (%) in UDC",
            "generator_pdc":"Separate generator PDC readback (%)",
            "raw_snapshot_fields":"setpoint_percent is mode-dependent nominal; actual_power_percent is raw PDC",
            "basis":"See each snapshot's power_basis; demo readings are synthetic"}
        data["growth_estimation"]={"settings":growth_sampling.record(),"status_codes":ESTIMATE_STATUS_CODES,
            "provenance":"Derived trends share the source balance event sequence; raw payload is unchanged",
            "simulation":simulation,"demo_time_basis":"host acquisition seconds, independent of accelerated plot time"}
        self.recorder=recorder_factory(path,data,queue_size=recording_queue_size,commit_interval=commit_interval)
        from .trial_journal import TrialJournal
        self.trials=TrialJournal(self)

    def start(self):self.recorder.start()

    @property
    def growth_sampling(self):return self._mass_estimator.settings

    def mass_rate_estimate(self):
        """Immutable passive estimate, never a plot fit or a control command."""
        with self._lock:
            estimate=self._mass_estimator.snapshot(self._clock())
            if self._closed:return replace(estimate,status="stopped")
            if self.recorder.status.fault:return replace(estimate,status="recording_fault")
            return estimate

    def close(self):
        with self._lock:self._closed=True
        finished=self.recorder.close()
        if finished and self._temporary is not None:
            try:self._temporary.cleanup()
            except OSError as error:self.recorder.report_fault(f"Could not remove temporary demo recording: {error}")
        return finished

    @property
    def temporary(self):return self._temporary is not None

    def start_growth_demo(self,plan,**options):
        if not self.simulation:raise ValueError("Growth playback is available only in Demo mode. No physical controller is implemented.")
        from .growth_demo import DemoGrowthRun
        with self._lock:
            if self.growth_demo is not None and self.growth_demo.active:raise ValueError("End the current demo first")
            self._mass_estimator.invalidate("collecting")
            self.growth_demo=DemoGrowthRun(plan,**options)
            run=self.growth_demo
        self.put(DeviceEvent.now("growth","demo_started",{"plan":plan.to_dict(),"scenario":run.scenario,"speed":run.speed,
            "baseline_g":run.baseline_g,"started_utc":run.started_utc,"trial_name":run.trial_name,
            "run_id":run.run_id,"log_stem":run.log_stem}))
        return run

    def end_growth_demo(self):
        with self._lock:
            run=self.growth_demo
            if run is not None:run.stop()
            self.growth_demo=None
            self._mass_estimator.invalidate("collecting")
        if run is not None:self.put(DeviceEvent.now("growth","demo_ended",{"elapsed_h":run.elapsed_h,
            "run_id":run.run_id,"trial_name":run.trial_name,"state":run.state}))

    @property
    def fault(self):return "; ".join(message for message in (self.recorder.status.fault,self._ui_fault) if message)

    def latest(self,device):
        """Controller-facing reading and acquisition timestamps, not a GUI value."""
        with self._lock:return self._latest.get(device)

    @property
    def shutdown_errors(self):
        # Survives the event pump stopping, a full mailbox and recorder close.
        with self._lock:
            return dict(self._shutdown_errors)

    def _reference_event(self, event):
        if event.kind not in {"command_requested", "command", "reference_cancelled", "reference_failed"}:
            return
        if not isinstance(event.payload, dict):
            return
        device = event.device
        label = event.payload.get("label")
        if (device, label) not in {("balance", "tare"), ("translation", "set reference zero")}:
            return
        pending = self._pending_references[device]
        token = event.payload.get("request_id")
        if event.kind == "command_requested":
            self._reference_epochs[device] += 1
            if len(pending) >= 66:  # Worker queue plus a command in transit and one executing.
                self._ui_fault = "Too many pending reference operations"
                self._reference_ready_after[device] = math.inf
                return
            pending.add(token)
        else:
            if token is None and len(pending) == 1:
                token = next(iter(pending))  # compatibility with earlier event producers
            if token not in pending:
                return
            pending.remove(token)
            if event.kind == "command":
                self._reference_ready_after[device] = (event.monotonic_s if event.monotonic_s is not None
                                                       else self._clock())
            elif event.kind == "reference_failed":
                # Unknown device outcome. Only a later confirmed reference releases it.
                self._reference_ready_after[device] = math.inf
            # A cancelled command never reached the device. Keep the prior cutoff.
        if device == "balance":
            self._mass_estimator.invalidate("reference_changed")
            self._calibration_mass.clear()

    def calibration_mass_history(self, balance_sequence):
        with self._lock:
            if balance_sequence != self._latest_sequences.get("balance"):
                return ()
            return tuple(self._calibration_mass)

    def trial_readings(self):
        """Consistent cache snapshot; no instrument access or database queries."""
        with self._lock:
            return (dict(self._latest),dict(self._states),dict(self._latest_sequences),self._clock(),
                    dict(self._reference_epochs),{device: math.inf if self._pending_references[device] else stamp
                        for device, stamp in self._reference_ready_after.items()})

    def append_trial_event(self,payload,*,timeout=5.):
        """Run off Tk. Acknowledgement follows FULL-synchronous SQLite commit."""
        encoded=json.dumps(json_value(payload),allow_nan=False,separators=(",",":"))
        if len(encoded.encode("utf-8"))>65536:raise ValueError("Trial record exceeds 64 KiB")
        receipt=CommitReceipt()
        with self._lock:
            if self._closed or self.recorder.status.fault:raise RuntimeError("Recording is closed or unhealthy")
            if payload["kind"]=="trial_calibrated" and self.regulation_active:
                raise ValueError("Automatic regulation became active; calibration was not committed")
            snapshot=payload["state"]["reference"]["snapshot"]
            if payload["kind"] in {"trial_started","trial_calibrated"} and snapshot["reference_epochs"]!=self._reference_epochs:
                raise ValueError("A tare or motor-reference change occurred during review; reconcile the references first")
            if payload["kind"] == "trial_calibrated" and payload["state"].get("shape_alignment"):
                # The recorder may lag the worker. Check accepted events again
                # inside the same lock that orders the new reference segment.
                alignment = payload["state"]["shape_alignment"]
                through = next((source["through_sequence"] for source in alignment["sources"]
                                if source["recording_id"] == self.session_id), 0)
                if self._alignment_incident and self._alignment_incident[0] > through:
                    issue = self._alignment_incident[1].replace("_", " ")
                    raise ValueError(f"Recorded {issue} since shape review. Start a fresh attempt.")
            if payload["kind"] in {"trial_started", "trial_calibrated"}:
                from .trial_journal import fresh_snapshot
                current = fresh_snapshot(self)
                if (abs(Decimal(current["motor_position_mm"]) - Decimal(snapshot["motor_position_mm"]))
                        > RETREAT_TOLERANCE_MM):
                    raise ValueError("Translation changed before saving. Review the current feedback.")
                if not self.simulation:
                    before = snapshot["translation_safety"]["configuration"]
                    after = current["translation_safety"]["configuration"]
                    if any(before[key] != after[key] for key in ("part", "serial", "resolution", "encoder")):
                        raise ValueError("Motor identity or scaling changed before saving")
                if any(not 0 <= self._clock() - ref["monotonic_s"] <= 5
                       for ref in snapshot["readings"].values()):
                    raise ValueError("Reference readings expired before saving. Review live feedback.")
            self._sequence+=1;sequence=self._sequence;stamp=self._clock()
            record=Record(sequence,datetime.now(timezone.utc).isoformat(),stamp,stamp-self.started_monotonic,
                          "growth",payload["kind"],encoded,(),receipt)
            if not self.recorder.put(record):raise RuntimeError("Trial change was not accepted by the recorder")
            if payload["kind"] == "trial_started":
                self._alignment_guard = AlignmentGuard(snapshot["motor_position_mm"])
                self._alignment_incident = None
        if not receipt.done.wait(timeout):
            self.recorder.report_fault("Trial commit outcome unknown: reopen the recording to review before further changes")
            raise RuntimeError(self.recorder.status.fault)
        if receipt.error:raise RuntimeError(f"Trial change could not be committed: {receipt.error}")
        return sequence

    def device_state(self,device):
        with self._lock:return self._states.get(device)

    def history(self,channel):
        with self._lock:return tuple(sorted(self._histories[channel]))

    def put(self,event,block=True,timeout=None):
        # Session handoff payloads contain live workers, not experiment data.
        lifecycle=event.kind in {"session_ready","session_error"}
        with self._lock:
            self._reference_event(event)
            if event.kind == "shutdown_result" and event.device in {"generator","translation","balance","rotation"}:
                if event.payload["error"]:
                    self._shutdown_errors[event.device] = event.payload["error"]
            if self.simulation and self.growth_demo is not None and event.kind=="reading":
                event=DeviceEvent(event.device,event.kind,self.growth_demo.project(event.payload),event.received_at,event.monotonic_s)
            quality_error=None
            cache_allowed=event.device in self._states or len(self._states)<16
            if not cache_allowed and not lifecycle:
                self._ui_fault="Too many device identities in this session"
            if self._closed and event.kind=="reading":
                self.recorder.report_fault("A reading arrived after recording was closed",rejected=True)
            if not lifecycle and not self._closed:
                self._sequence+=1
                stamp=event.monotonic_s if event.monotonic_s is not None else self._clock()
                elapsed=stamp-self.started_monotonic
                try:values=trend_values(event) if cache_allowed else {}
                except (ValueError,TypeError,ArithmeticError) as error:
                    quality_error=error;values={}
                if event.device=="balance" and event.kind=="reading":
                    # The device worker publishes once here. Plot reduction and
                    # the coalesced GUI mailbox never supply estimator samples.
                    if quality_error is not None or not isinstance(event.payload,BalanceSnapshot):
                        self._mass_estimator.invalidate("invalid")
                    elif event.monotonic_s is None:
                        self._mass_estimator.invalidate("invalid_timestamp")
                    elif self._pending_references["balance"] or event.monotonic_s<=self._reference_ready_after["balance"]:
                        self._mass_estimator.invalidate("reference_changed")
                    else:
                        try:
                            self._mass_estimator.update(seconds=event.monotonic_s,
                                mass_g=mass_in_grams(event.payload.value,event.payload.unit),
                                sequence=self._sequence,acquired_utc=event.received_at)
                        except (ValueError,TypeError,ArithmeticError):self._mass_estimator.invalidate("invalid")
                    # Preserve the complete raw history. The longer calibration fit must
                    # only see consecutive stable data from the same reference.
                    if (quality_error or not isinstance(event.payload, BalanceSnapshot) or not event.payload.stable
                            or event.monotonic_s is None or not math.isfinite(stamp) or "weight_g" not in values
                            or self._pending_references["balance"] or stamp <= self._reference_ready_after["balance"]):
                        self._calibration_mass.clear()
                    else:
                        if self._calibration_mass and not 0 < elapsed-self._calibration_mass[-1][0] <= self.growth_sampling.maximum_gap_seconds:
                            self._calibration_mass.clear()
                        self._calibration_mass.append((elapsed, values["weight_g"]))
                    values.update(self._mass_estimator.trends())
                elif event.device=="balance" and event.kind in {"state","error"}:
                    self._calibration_mass.clear()
                    self._mass_estimator.invalidate("collecting" if event.kind=="state" and event.payload=="connected" else "disconnected")
                if event.kind=="reading" and cache_allowed:
                    if quality_error is None:
                        self._latest[event.device]=event
                        self._latest_sequences[event.device]=self._sequence
                        self._states[event.device]=event
                    else:
                        fault=DeviceEvent(event.device,"error",quality_error,event.received_at,event.monotonic_s)
                        self._states[event.device]=fault
                        self._ui_states[(event.device,"error")]=fault
                        self._ui_readings.pop(event.device,None)
                    for channel,value in values.items():self._histories[channel].append((elapsed,value))
                if event.kind in {"state","error","cooling_trip"} and cache_allowed:self._states[event.device]=event
                try:
                    data=json_value(event.payload)
                    if quality_error is not None and isinstance(data,dict):data["_quality_error"]=str(quality_error)
                    issue = self._alignment_guard.observe(event.device, event.kind, data)
                    if issue:
                        self._alignment_incident = (self._sequence, issue)
                    payload=json.dumps(data,allow_nan=False,separators=(",",":"))
                    if len(payload)>65536:raise ValueError("event payload exceeds 64 KiB")
                    self.recorder.put(Record(self._sequence,event.received_at.isoformat(),stamp,elapsed,
                        event.device,event.kind,payload,tuple(values.items())))
                except Exception as error:self.recorder.report_fault(f"Could not record event: {error}",rejected=True)
            if event.kind == "shutdown_result":
                return
            if event.kind=="reading":
                if cache_allowed and quality_error is None:self._ui_readings[event.device]=event
            elif event.kind in {"state","error","cooling_trip","connection_progress","device_scan_progress","log"}:
                if event.kind in {"error","cooling_trip"} or event.kind=="state" and event.payload=="disconnected":
                    self._ui_readings.pop(event.device,None)
                key=(event.device,event.kind)
                if key not in self._ui_states and len(self._ui_states)>=self._ui_state_limit:
                    self._ui_fault="Interface status queue full"
                else:self._ui_states[key]=event
            else:
                try:self._signals.put_nowait(event)
                except Full:
                    # Session handoff carries the next backend and is also how
                    # the GUI learns to review the previous shutdown receipts.
                    if lifecycle and self._handoff is None:
                        self._handoff = event
                    else:
                        self._ui_fault="Interface command/event queue full; some notifications were not displayed"

    def get_nowait(self):
        fault=self.fault
        if fault and fault!=self._last_fault:
            self._last_fault=fault
            return DeviceEvent.now("system","recording_fault" if self.recorder.status.fault else "backend_fault",fault)
        with self._lock:
            if self._handoff is not None:
                event, self._handoff = self._handoff, None
                return event
        try:return self._signals.get_nowait()
        except Empty:pass
        with self._lock:
            if self._ui_states:return self._ui_states.popitem(last=False)[1]
            if self._ui_readings:return self._ui_readings.popitem(last=False)[1]
        raise Empty


def read_recorded_history(path,channel,*,start_s=0.,end_s=None,max_points=2000):
    """Bounded results; SQLite spills large sort work to disk, not Python RAM."""
    if type(max_points) is not int or not 4<=max_points<=20000:
        raise ValueError("History point limit must be an integer between 4 and 20000")
    uri=Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True,timeout=3)) as connection:
        connection.execute("PRAGMA cache_size=-4096")
        connection.execute("PRAGMA temp_store=FILE")
        if end_s is None:
            end_s=connection.execute("SELECT MAX(elapsed_s) FROM trends WHERE channel=?",(channel,)).fetchone()[0]
        if end_s is None or end_s<start_s:return ()
        basic=connection.execute("SELECT elapsed_s,value FROM trends WHERE channel=? AND elapsed_s BETWEEN ? AND ? "
            "ORDER BY elapsed_s,sequence LIMIT ?",(channel,start_s,end_s,max_points+1)).fetchall()
        if len(basic)<=max_points:return tuple(basic)
        buckets=max(1,(max_points-2)//2)
        width=max((end_s-start_s)/buckets,1e-9)
        rows=connection.execute("""
            WITH bucketed AS (
                SELECT sequence,elapsed_s,value,MIN(CAST((elapsed_s-?)/? AS INTEGER),?) AS bucket
                FROM trends WHERE channel=? AND elapsed_s BETWEEN ? AND ?
            ), ranked AS (
                SELECT elapsed_s,value,sequence,
                    ROW_NUMBER() OVER (PARTITION BY bucket ORDER BY value,elapsed_s,sequence) AS low,
                    ROW_NUMBER() OVER (PARTITION BY bucket ORDER BY value DESC,elapsed_s DESC,sequence DESC) AS high,
                    ROW_NUMBER() OVER (ORDER BY elapsed_s,sequence) AS first,
                    ROW_NUMBER() OVER (ORDER BY elapsed_s DESC,sequence DESC) AS last
                FROM bucketed
            )
            SELECT elapsed_s,value FROM ranked WHERE low=1 OR high=1 OR first=1 OR last=1 ORDER BY elapsed_s,sequence LIMIT ?
            """,(start_s,width,buckets-1,channel,start_s,end_s,max_points)).fetchall()
        return tuple(rows)


COOLING_HISTORY_LIMIT = 200


def read_cooling_trips(path, *, start_s, end_s):
    """Return recorded trip events newest first, independent of plot sampling."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as connection:
        rows = connection.execute("""
            SELECT utc, payload_json FROM events
            WHERE device='generator' AND kind='cooling_trip' AND elapsed_s BETWEEN ? AND ?
            ORDER BY sequence DESC LIMIT ?
        """, (start_s, end_s, COOLING_HISTORY_LIMIT + 1))
        events = tuple((datetime.fromisoformat(utc), json.loads(payload))
                       for utc, payload in rows.fetchmany(COOLING_HISTORY_LIMIT))
        return events, rows.fetchone() is not None


def read_recording_summary(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as connection:
        metadata={key:json.loads(value) for key,value in connection.execute("SELECT key,value FROM metadata")}
        last=connection.execute("SELECT MAX(elapsed_s) FROM events").fetchone()
        metadata["end_s"]=last[0] if last[0] is not None else 0.
        return metadata
