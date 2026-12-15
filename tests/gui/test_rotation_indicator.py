from types import SimpleNamespace

import pytest

from cz_control.gui import rotation_widgets
from cz_control.gui.rotation_widgets import RotationIndicator, rotor_phase
from cz_control.gui.runtime import RotationSnapshot
from cz_control.gui.theme import BLUE


def test_speed_illustration_uses_mean_rpm_and_wraps_phase():
    assert rotor_phase(0,10,.1)==pytest.approx(6)
    assert rotor_phase(0,-10,.1)==pytest.approx(354)
    assert rotor_phase(359,10,.1)==pytest.approx(5)
    assert rotor_phase(30,0,1)==30


def test_hidden_indicator_does_not_draw_or_integrate_hidden_animation(monkeypatch):
    monkeypatch.setattr(rotation_widgets,"time",SimpleNamespace(monotonic=lambda:10))
    scheduled=[]
    indicator=SimpleNamespace(live=True,received=9,phase=30,reading=RotationSnapshot(10,10,True,0),
        stale_after=5,_last=9,winfo_ismapped=lambda:False,redraw=lambda:pytest.fail("hidden indicator must not draw"),
        after=lambda *args:scheduled.append(args) or "timer",_tick=lambda:None)
    RotationIndicator._tick(indicator)
    assert indicator.phase==30
    assert len(scheduled)==1


def test_stale_feedback_freezes_the_speed_illustration(monkeypatch):
    monkeypatch.setattr(rotation_widgets,"time",SimpleNamespace(monotonic=lambda:10))
    indicator=SimpleNamespace(live=True,received=1,phase=30,reading=RotationSnapshot(10,10,True,0),stale_after=5,
        _last=9,winfo_ismapped=lambda:True,redraw=lambda:None,after=lambda *args:None,_tick=lambda:None)
    RotationIndicator._tick(indicator)
    assert indicator.live is False
    assert indicator.phase==30


@pytest.mark.parametrize("actual,requested,enabled,phrase",[(9,10,True,"Positive rotation"),
    (-9,-10,True,"Negative rotation"),(0,1,True,"Zero RPM reported"),(2,0,False,"Coasting")])
def test_rotation_display_distinguishes_feedback_from_requested_rpm(actual,requested,enabled,phrase):
    texts=[];lines=[]
    indicator=SimpleNamespace(reading=RotationSnapshot(actual,requested,enabled,0),phase=0,live=True,
        winfo_ismapped=lambda:True,delete=lambda *args:None,winfo_width=lambda:350,winfo_height=lambda:100,
        create_text=lambda *args,**kw:texts.append(kw["text"]),create_oval=lambda *args,**kw:None,
        create_line=lambda *args,**kw:lines.append((args,kw)))
    RotationIndicator.redraw(indicator)
    assert phrase in texts
    assert "Mean RPM · blue mark = requested" in texts
    assert any(options.get("fill")==BLUE for args,options in lines)
