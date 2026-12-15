"""Exercise the CZ desktop and recorder using only temporary, simulated data."""

import argparse
import platform
import sys
import time
from itertools import pairwise
from pathlib import Path
from zoneinfo import ZoneInfo

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import psutil

from cz_control.gui import cli
from cz_control.gui.backend import SessionBackend
from cz_control.gui.window_layout import windows_desktop


def check_windows_clearance(app):
    """Measure the mapped client, including any title/menu offset Windows applied."""
    desktop = windows_desktop(app.winfo_screenwidth(), app.winfo_screenheight())
    bottom = app.winfo_rooty() + app.winfo_height()
    clearance = desktop.top + desktop.height - bottom
    print(f"Windows work area {desktop.width}x{desktop.height}, "
          f"space below window content {clearance} px")
    if clearance < 0:
        raise RuntimeError("The bottom of the dashboard extends beyond the Windows work area.")


def check_visible_control(button):
    """A button can be mapped but clipped by any of its parent frames."""
    name = button.cget("text")
    if not button.winfo_ismapped():
        raise RuntimeError(f"Manual setup: {name} is hidden.")
    x, y = button.winfo_rootx(), button.winfo_rooty()
    w, h = button.winfo_width(), button.winfo_height()
    if w < button.winfo_reqwidth() or h < button.winfo_reqheight():
        raise RuntimeError(f"Manual setup: {name} is compressed to {w}x{h}.")
    parent = button.master
    while parent is not None:
        dx, dy = x - parent.winfo_rootx(), y - parent.winfo_rooty()
        if dx < 0 or dy < 0 or dx + w > parent.winfo_width() or dy + h > parent.winfo_height():
            raise RuntimeError(f"Manual setup: {name} is clipped by its container.")
        parent = parent.master


def check_manual_controls(app):
    """Check the rendered simulation after navigation without pressing any buttons."""
    app._switch_workspace("setup")
    app.update_idletasks()
    rows = ((app.ramp_button, app.hold_button, app.output_off_button, app.tare_button),
            (*app.translation_mode_buttons, app.translation_stop_button, app.rotation_stop_button))
    if app._manual_layout == "tabs" and app.winfo_width() >= 1480 and app.winfo_height() >= 900:
        raise RuntimeError("Manual setup: expected all four instruments together on this display.")
    for index, buttons in enumerate(rows):
        if app._manual_layout == "tabs":
            app._manual_groups.select(index)
            app.update_idletasks()
        for button in buttons:
            check_visible_control(button)
    print(f"Manual setup: all four instruments checked, layout {app._manual_layout}")


def simulated_workers(session):
    defaults = cli.build_parser().parse_args([])
    settings = cli.ConnectionSettings(translation_host="")
    workers, _ = cli._build_workers(
        True, settings, session,
        poll_interval=defaults.poll_interval,
        balance_interval=defaults.balance_interval,
        setpoint_scale=defaults.setpoint_scale,
        max_rotation_rpm=defaults.max_rotation_rpm,
    )
    return settings, workers


def exercise_dashboard(session, settings, workers, seconds):
    # No session builder, remembered addresses, discovery or physical startup.
    app = cli.ControlDashboard(
        workers, session, simulation=True, controls_enabled=False,
        maximum_power_percent=settings.maximum_power, connection_settings=settings,
        session_builder=None, device_discovery=None,
    )
    app.title("CZ Control - workstation check (simulation only)")
    started = previous = time.monotonic()
    longest = 0.0
    switches = 0
    failure = None
    complete = False

    def failed(_kind, error, _traceback):
        nonlocal failure
        failure = error
        app.quit()

    def tick():
        nonlocal previous, longest, switches, complete
        now = time.monotonic()
        longest = max(longest, now - previous)
        previous = now
        if now - started >= seconds:
            complete = True
            app.quit()
            return
        if now - started >= 3 * (switches + 1):
            page = ("growth", "materials", "setup")[switches % 3]
            app._switch_workspace(page)
            if app._workspace_mode != page or app.events is not session:
                raise RuntimeError("The workspace or monitoring session did not persist.")
            switches += 1
        app.after(100, tick)

    app.report_callback_exception = failed
    app.protocol("WM_DELETE_WINDOW", app.quit)
    app.after(100, tick)
    try:
        app.mainloop()
        if failure is not None:
            raise failure
        if not complete or switches < 3:
            raise RuntimeError("The desktop check was interrupted.")
        w, h = app.winfo_width(), app.winfo_height()
        sw, sh = app.winfo_screenwidth(), app.winfo_screenheight()
        print(f"Desktop {sw}x{sh}, window {w}x{h}, {switches} workspace changes")
        print(f"Longest interval between 100 ms interface checks: {longest * 1000:.0f} ms")
        if not (200 < w <= sw and 200 < h <= sh):
            raise RuntimeError("The window did not fit the screen.")
        if longest > 1:
            raise RuntimeError("The interface went more than one second without responding.")
        if sys.platform == "win32":
            check_windows_clearance(app)
            check_manual_controls(app)
    finally:
        app.destroy()


def check_monitoring(session, workers, seconds):
    for channel, device in (
        ("weight_g", "balance"), ("power_actual", "generator"),
        ("rotation_rpm", "rotation"), ("position_mm", "translation"),
    ):
        period = workers[device].interval_seconds
        times = [stamp for stamp, _ in session.history(channel)]
        if len(times) < max(2, 0.9 * seconds / period):
            raise RuntimeError(f"Too few {channel} readings ({len(times)}).")
        gaps = [b - a for a, b in pairwise(times)]
        if min(gaps) <= 0 or max(gaps) > 3 * period:
            raise RuntimeError(f"Unexpected time gap in {channel}.")
        rate = (len(times) - 1) / (times[-1] - times[0])
        print(f"{channel}: {len(times)} readings, {rate:.2f} Hz, longest gap {max(gaps):.3f} s")
    fit = session.mass_rate_estimate()
    if fit.status != "available":
        raise RuntimeError(f"Mass-rate estimate is {fit.status}.")
    print(f"Mass-rate fit: {fit.count} readings over {fit.span_seconds:.1f} s")


def run_check(*, headless):
    if sys.maxsize <= 2**32 or sys.version_info < (3, 12):
        raise RuntimeError("Activate the 64-bit Python 3.12 environment first.")
    ZoneInfo("Europe/Paris")  # Check the growth calendar's time zone database.
    print(f"{platform.system()} {platform.machine()}, Python {platform.python_version()}, "
          f"{psutil.virtual_memory().total / 2**30:.1f} GiB RAM")
    session = SessionBackend(simulation=True, temporary=True)
    settings, workers = simulated_workers(session)
    seconds = session.growth_sampling.mass_rate_window_seconds + 5
    print(f"Simulation only. Allow {seconds:.0f} seconds. "
          + ("Desktop skipped." if headless else "The dashboard will switch pages and close automatically."),
          flush=True)
    start = time.monotonic()
    cpu = time.process_time()
    try:
        session.start()
        if headless:
            for worker in workers.values():
                worker.start()
            time.sleep(seconds)
        else:
            exercise_dashboard(session, settings, workers, seconds)
        check_monitoring(session, workers, seconds)
        print(f"CPU time {time.process_time() - cpu:.1f} s over {time.monotonic() - start:.1f} s, "
              f"current process memory {psutil.Process().memory_info().rss / 2**20:.0f} MiB")
    finally:
        for worker in workers.values():
            worker.stop()
        session.close()
    status = session.recorder.status
    if session.fault or session.shutdown_errors or any(w.running for w in workers.values()):
        raise RuntimeError(session.fault or session.shutdown_errors or "A simulator did not stop.")
    if status.running or status.rejected or not status.accepted or status.accepted != status.committed:
        raise RuntimeError("Temporary recording did not flush all events.")
    print(f"Recording: {status.committed} events committed, {status.rejected} rejected.")
    print("PASS - simulated monitoring and recording" if headless else
          "PASS - desktop, simulated monitoring and recording")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless", action="store_true", help="skip the desktop on machines without a display")
    args = parser.parse_args()
    try:
        run_check(headless=args.headless)
    except Exception as error:
        sys.exit(f"FAIL - {type(error).__name__}: {error}")
