"""Startup geometry is deterministic, display-aware and does not clip the window."""

import pytest
from cz_control.gui.window_layout import WindowsDesktop, startup_layout, windows_desktop


@pytest.mark.parametrize('width,height', [(1280,800),(1366,768),(1440,900),(1512,982),
                                         (1728,1117),(1920,1080),(2560,1440),(3440,1440)])
def test_fixed_window_fits_logical_display_and_leaves_desktop_margins(width,height):
    layout=startup_layout(width,height)
    assert layout.x>=0 and layout.y>=0
    assert layout.x+layout.width<=width-24
    assert layout.y+layout.height<=height-56
    assert layout.width<=1600 and layout.height<=1000
    assert layout.width/layout.height<=1.81


def test_small_display_selects_compact_controls_and_visible_header_navigation():
    layout=startup_layout(1366,768)
    assert layout.compact and not layout.sidebar


def test_large_display_retains_all_four_instrument_cards_and_sidebar():
    layout=startup_layout(1920,1080)
    assert not layout.compact and layout.sidebar


def test_macos_usable_desktop_is_smaller_than_its_full_screen():
    layout=startup_layout(1728,1117,maximum_width=1728,maximum_height=993)
    assert layout.height==969
    assert layout.width==1600


@pytest.mark.parametrize("width,height,desktop", [
    (1920, 1080, WindowsDesktop(0, 0, 1920, 1032, 64)),
    (1920, 1080, WindowsDesktop(0, 48, 1920, 1032, 76)),
    (1366, 768, WindowsDesktop(0, 0, 1366, 728, 64)),
    (1536, 864, WindowsDesktop(80, 0, 1456, 864, 80)),
    (2560, 1440, WindowsDesktop(0, 0, 2560, 1344, 108)),
])
def test_windows_whole_frame_clears_work_area_edges(width, height, desktop):
    layout = startup_layout(width, height, windows=desktop)
    assert layout.x >= desktop.left + 24 and layout.y >= desktop.top + 16
    assert layout.x + layout.width <= desktop.left + desktop.width - 24
    assert layout.y + layout.height + desktop.decorations <= desktop.top + desktop.height - 16
    if height == 1080:
        assert layout.height < startup_layout(width, height).height
        assert layout.sidebar and not layout.compact


@pytest.mark.parametrize("width,height", [(1920, 1080), (1680, 1000), (1536, 864)])
def test_windows_taskbar_adjustment_only_changes_height_and_position(width, height):
    original = startup_layout(width, height)
    desktop = WindowsDesktop(0, 0, width, height - 48, 64)
    fitted = startup_layout(width, height, windows=desktop)
    assert fitted.height == height - 144
    assert (fitted.width, fitted.sidebar, fitted.compact) == (
        original.width, original.sidebar, original.compact)


def test_win32_work_area_is_converted_to_tk_coordinates(monkeypatch):
    import ctypes
    from types import SimpleNamespace

    def monitor(window, flag):
        assert window is None and flag == 1
        return 2**40

    def info(handle, pointer):
        assert handle == 2**40 and pointer._obj.size == ctypes.sizeof(pointer._obj)
        pointer._obj.monitor.right = 2880
        pointer._obj.monitor.bottom = 1620
        pointer._obj.work.right = 2880
        pointer._obj.work.bottom = 1548
        return True

    user = SimpleNamespace(MonitorFromWindow=monitor, GetMonitorInfoW=info,
                           GetSystemMetrics={4: 48, 15: 30, 33: 10, 92: 5}.__getitem__)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user), raising=False)
    assert windows_desktop(1920, 1080) == WindowsDesktop(0, 0, 1920, 1032, 72)
    user.GetMonitorInfoW = lambda *args: False
    assert windows_desktop(1920, 1080) == WindowsDesktop(0, 0, 1920, 1032, 64)


def test_window_is_not_frozen_at_tk_placeholder_before_selected_geometry_is_realized():
    from types import SimpleNamespace
    from cz_control.gui.apple_shell import AppleControlDashboard
    calls=[]
    layout=startup_layout(1728,1117,maximum_width=1728,maximum_height=993)
    app=SimpleNamespace(_closing=False,_layout=layout,_size_lock_attempts=0,
        winfo_width=lambda:200,winfo_height=lambda:200,
        geometry=lambda value:calls.append(('geometry',value)),
        after=lambda *args:calls.append(('after',args)),
        resizable=lambda *args:calls.append(('resizable',args)),
        minsize=lambda *args:calls.append(('minsize',args)),
        maxsize=lambda *args:calls.append(('maxsize',args)),
        tk=SimpleNamespace(call=lambda *args:None),_w='.')
    app._lock_startup_window=lambda:AppleControlDashboard._lock_startup_window(app)
    app._lock_startup_window()
    assert [name for name,_ in calls]==['geometry','after']
    calls.clear()
    app.winfo_width=lambda:layout.width
    app.winfo_height=lambda:layout.height
    app._lock_startup_window()
    assert calls==[('resizable',(False,False)),('minsize',(1600,969)),('maxsize',(1600,969))]


@pytest.mark.parametrize("available,rows,expected", [
    (887, 733, "below"), (806, 695, "beside"), (726, 695, "beside"),
    (594, 695, "tabs"), (726, 730, "tabs"),
])
def test_prefer_all_cards_before_falling_back_to_tabs(available, rows, expected):
    from cz_control.gui.window_layout import manual_layout
    assert manual_layout(available, rows, 151) == expected


def test_placeholder_metrics_do_not_lock_app_to_a_tiny_size():
    for values in ((0, 0), (200, 200), (1440, 900)):
        result = startup_layout(*values, maximum_width=200, maximum_height=-28)
        assert result.width > 1000 and result.height > 700
