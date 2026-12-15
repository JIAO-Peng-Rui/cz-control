"""The planned 2 Hz / 30 s estimator consumes acquisitions, never plot points."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import json
import sqlite3
from types import SimpleNamespace

import pytest

from cz_control.growth_estimation import (GrowthSamplingSettings, PLANNED_GROWTH_SAMPLING,
    RollingMassEstimator, mass_in_grams)
from cz_control.gui.apple_shell import AppleControlDashboard
from cz_control.gui.backend import SessionBackend, read_recording_summary
from cz_control.gui.cli import build_parser
from cz_control.gui.growth_display import GrowthDashboard, planned_measurement_text
from cz_control.gui.runtime import BalanceSnapshot, DeviceEvent
from test_workspace_continuity import dashboard
from test_trial_journal import backend, plan, start


UTC=datetime(2026,12,9,tzinfo=timezone.utc)


class Clock:
    now=0.
    def __call__(self):return self.now


def acquire(estimator,t,*,mass=None,sequence=1,base=0.):
    return estimator.update(seconds=base+t,mass_g=D("245.6")+D(str(t))*D(".0001") if mass is None else mass,
        sequence=sequence,acquired_utc=UTC+timedelta(seconds=t))


def test_planned_sampling_is_shared_immutable_and_visible_in_unfinished_ui():
    settings=PLANNED_GROWTH_SAMPLING
    assert settings.sample_period_seconds==build_parser().parse_args([]).balance_interval==.5
    assert settings.readings_per_second==2 and settings.mass_rate_window_seconds==30
    assert settings.record()["pre_smoothing_seconds"]==0
    assert "2 readings/s" in planned_measurement_text() and "30 seconds" in planned_measurement_text()
    assert "not implemented" in planned_measurement_text()
    with pytest.raises(FrozenInstanceError):settings.mass_rate_window_seconds=60


@pytest.mark.parametrize("options",[
    {"sample_period_seconds":0},{"sample_period_seconds":float("nan")},
    {"sample_period_seconds":float("inf")},{"sample_period_seconds":True},
    {"mass_rate_window_seconds":-1},{"mass_rate_window_seconds":float("inf")},
    {"maximum_samples":2},{"maximum_samples":True},{"maximum_samples":100000},
    {"sample_period_seconds":.0001},{"mass_rate_window_seconds":.1}])
def test_invalid_or_unbounded_settings_are_rejected(options):
    with pytest.raises(ValueError):GrowthSamplingSettings(**options)


def test_thirty_seconds_uses_original_samples_with_full_window_warmup_and_real_timestamps():
    estimator=RollingMassEstimator()
    for i in range(60):result=acquire(estimator,i/2,sequence=i+1,base=1e9)
    assert result.status=="collecting" and result.count==60 and result.span_seconds==29.5
    result=acquire(estimator,30,sequence=61,base=1e9)
    assert result.status=="available" and result.count==61 and result.span_seconds==30
    assert result.slope_g_h==pytest.approx(.36) and result.rms_g==pytest.approx(0,abs=1e-14)
    assert result.fitted_mass_g==D("245.603") and result.observed_readings_per_second==2
    for i in range(61,81):result=acquire(estimator,i/2,sequence=i+1,base=1e9)
    assert result.count==61 and result.first_sequence==21 and result.last_sequence==81
    assert result.first_acquired_utc==UTC+timedelta(seconds=10)


def test_small_mass_changes_on_large_gross_weight_and_equal_values_are_preserved():
    estimator=RollingMassEstimator()
    for i in range(61):
        t=D(i)/2
        result=acquire(estimator,float(t),mass=D("1000000000")+t*D(".000000001"))
    assert result.slope_g_h==pytest.approx(.0000036,rel=1e-10)
    estimator=RollingMassEstimator()
    for i in range(61):result=acquire(estimator,i/2,mass=D("245.6"))
    assert result.count==61 and result.slope_g_h==0 and result.status=="available"


def test_actual_cadence_changes_point_count_but_not_thirty_second_window():
    estimator=RollingMassEstimator()
    # 1 Hz input, despite a 2 Hz request: report the actual rate, not 60 invented points.
    for i in range(41):result=acquire(estimator,i,sequence=i+1)
    assert result.status=="available" and result.count==31 and result.span_seconds==30
    assert result.observed_readings_per_second==1 and result.slope_g_h==pytest.approx(.36)
    assert mass_in_grams(D(".2456"),"kg")==mass_in_grams(D("245600"),"mg")==D("245.6")


def test_gap_duplicate_time_and_staleness_are_explicit_and_never_bridged():
    estimator=RollingMassEstimator()
    for i in range(61):acquire(estimator,i/2)
    before=estimator.snapshot(30)
    assert estimator.snapshot(32).status=="stale" and estimator.snapshot(32).count==61
    assert estimator.snapshot(30)==before  # a status query does not mutate history
    result=acquire(estimator,32)
    assert result.status=="gap" and result.count==1 and result.slope_g_h is None
    assert acquire(estimator,32).status=="invalid_timestamp"
    assert estimator.snapshot(32).count==0
    assert acquire(estimator,33,mass=D("NaN")).status=="invalid"


def test_capacity_pressure_does_not_silently_shorten_a_fitting_window():
    estimator=RollingMassEstimator(GrowthSamplingSettings(maximum_samples=64))
    for i in range(65):result=acquire(estimator,i/1000)
    assert result.status=="capacity_exceeded" and result.count==1
    assert result.slope_g_h is None and len(estimator._points)<=64


def test_tiny_time_variance_is_reported_as_invalid_instead_of_dividing_by_zero():
    estimator=RollingMassEstimator()
    for t in (1e-200,2e-200,3e-200):result=acquire(estimator,t)
    assert result.status=="invalid_timestamp"


def test_session_owns_estimation_across_views_with_no_ui_consumer_and_records_raw_samples(tmp_path):
    clock=Clock()
    b=SessionBackend(tmp_path,simulation=False,history_size=3,monotonic=clock,commit_interval=.01)
    b.start()
    app=dashboard(AppleControlDashboard);app.events=b
    worker=SimpleNamespace(identity="one unchanged acquisition worker")
    app.workers={"balance":worker};app._display_reading=lambda *args:None
    estimator=b._mass_estimator
    field=SimpleNamespace(value="120")
    panel=SimpleNamespace(events=b,period_seconds=SimpleNamespace(get=lambda:field.value),
        mass_chart=SimpleNamespace(fit_window=6),period_status=SimpleNamespace(set=lambda *args:None),
        period_feedback=SimpleNamespace(configure=lambda **kw:None),refresh=lambda:None)
    try:
        for i in range(81):
            clock.now=i/2
            sample=BalanceSnapshot(D(".6")+D(str(clock.now))*D(".0001"),"g",False)
            b.put(DeviceEvent("balance","reading",sample,UTC+timedelta(seconds=clock.now),clock.now))
            previous=b.mass_rate_estimate()
            AppleControlDashboard._switch_workspace(app,("growth","materials","setup")[i%3])
            field.value=("30","300","21600")[i%3]
            GrowthDashboard._apply_period(panel)
            assert b.mass_rate_estimate()==previous and b._mass_estimator is estimator
            assert app.workers["balance"] is worker and not b.regulation_active
        result=b.mass_rate_estimate()
        assert result.status=="available" and result.count==61 and result.slope_g_h==pytest.approx(.36)
        assert len(b.history("weight_g"))==len(b.history("mass_rate_g_h"))==3
        assert len(b._ui_readings)==1 and b.recorder.status.accepted==81
    finally:b.close()
    assert b.mass_rate_estimate().status=="stopped"
    with sqlite3.connect(b.recorder.path) as db:
        records=db.execute("SELECT sequence,payload_json FROM events WHERE device='balance' AND kind='reading'").fetchall()
        assert len(records)==81 and set(json.loads(records[-1][1]))=={"value","unit","stable"}
        assert json.loads(records[-1][1])["value"]==str(sample.value)
        slope=db.execute("SELECT value FROM trends WHERE sequence=? AND channel='mass_rate_g_h'",(records[-1][0],)).fetchone()[0]
        assert slope==pytest.approx(.36)
    settings=read_recording_summary(b.recorder.path)["session"]["growth_estimation"]["settings"]
    assert settings["sample_period_seconds"]==.5 and settings["mass_rate_window_seconds"]==30


def test_tare_and_balance_errors_reset_estimation_while_recording_continues(tmp_path):
    clock=Clock();b=SessionBackend(tmp_path,monotonic=clock,commit_interval=.01);b.start()
    def publish(t,value=1):
        clock.now=t
        b.put(DeviceEvent("balance","reading",BalanceSnapshot(D(value),"g",True),UTC+timedelta(seconds=t),t))
    try:
        for i in range(61):publish(i/2)
        assert b.mass_rate_estimate().status=="available"
        b.put(DeviceEvent("balance","command_requested",{"label":"tare"},UTC,30.1))
        publish(30.5)
        assert b.mass_rate_estimate().status=="reference_changed"
        b.put(DeviceEvent("balance","command",{"label":"tare"},UTC,30.6))
        publish(31,".6")
        assert b.mass_rate_estimate().count==1 and b.mass_rate_estimate().slope_g_h is None
        b.put(DeviceEvent("balance","error",RuntimeError("link lost"),UTC,31.1))
        assert b.mass_rate_estimate().status=="disconnected"
        publish(31.5,".601")
        assert b.mass_rate_estimate().count==1
        b.recorder.report_fault("disk full")
        assert b.mass_rate_estimate().status=="recording_fault"
    finally:b.close()


def test_named_trial_freezes_agreed_sampling_settings(backend,plan):
    record=start(backend,plan)
    sampling=record["state"]["settings"]["growth_sampling"]
    assert sampling["planned_readings_per_second"]==2 and sampling["mass_rate_window_seconds"]==30
    assert sampling["physical_growth_feedback_enabled"] is False
