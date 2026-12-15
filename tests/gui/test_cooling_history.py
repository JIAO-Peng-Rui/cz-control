"""Recording-only inspection of generator cooling incidents."""

from datetime import datetime, timedelta, timezone
from queue import Queue
from threading import current_thread
from unittest.mock import Mock

from cz_control.gui import recording_view
from cz_control.gui.backend import COOLING_HISTORY_LIMIT, SessionBackend
from cz_control.gui.recording_view import RecordingHistory, cooling_history, cooling_trip_row
from cz_control.gui.runtime import DeviceEvent


START = datetime(2026, 12, 15, 15, 0, 0, 23000, tzinfo=timezone(timedelta(hours=1)))


def event(session, second, *, count=1, device="generator"):
    payload = {"fault": {"count": count, "function_number": 519, "fault_number": 50}, "previous": None}
    return DeviceEvent(device, "cooling_trip", payload, START + timedelta(seconds=second),
                       session.started_monotonic + second)


def test_trip_table_uses_all_committed_events_without_ui_polling_or_plot_samples(tmp_path):
    session = SessionBackend(tmp_path, history_size=2)
    session.start()
    try:
        for i in range(COOLING_HISTORY_LIMIT + 1):
            session.put(event(session, i))
        session.put(event(session, 3, device="other"))
        session.put(event(session, 3600, count=0))
    finally:
        session.close()
    path = session.recorder.path
    rows, text = cooling_history(path, 0, 3600)
    assert len(rows) == COOLING_HISTORY_LIMIT and "Latest" in text
    assert rows[0] == ("2026-12-15 15:00:00.023", "Check", "Unavailable", "—", "—", "—", "—", "—")
    rows, text = cooling_history(path, 2, 3)
    assert [row[0] for row in rows] == ["2026-12-15 14:00:03.023", "2026-12-15 14:00:02.023"]
    assert "Latest" not in text
    rows, text = cooling_history(path, 4000, 6000)
    assert not rows and "No 51950 events recorded" in text


def test_observed_power_never_substitutes_pdc_or_voltage_for_missing_udc_power():
    data = {"fault": {"count": 2, "function_number": 519, "fault_number": 50},
            "previous": {"setpoint_percent": "11", "actual_power_percent": "14"}}
    assert cooling_trip_row(START, data)[1:] == ("2", "Observed", "11.000", "—", "—", "—", "—")
    data.update(ramping=False, working_percent="0", target_percent="0")
    assert cooling_trip_row(START, data)[2:] == ("Holding", "11.000", "—", "0.000", "0.000", "—")


def test_history_refresh_reads_off_ui_thread_and_clears_previous_run_on_failure(tmp_path, monkeypatch):
    session = SessionBackend(tmp_path)
    session.start()
    session.put(event(session, 0))
    session.put(event(session, 4000))
    session.close()
    readers = []
    def read(*args):
        readers.append(current_thread())
        return cooling_history(*args)
    monkeypatch.setattr(recording_view, "cooling_history", read)
    dialog = Mock(_closed=False, _busy=False, _results=Queue(maxsize=1),
                  backend=session, path=session.recorder.path)
    dialog.range.get.return_value = "Last hour"
    dialog.trips.get_children.return_value = ()
    def refresh():
        RecordingHistory._load(dialog)
        result = dialog._results.get(timeout=3)
        dialog._results.put_nowait(result)
        RecordingHistory._poll(dialog)
        assert not dialog._busy
    refresh()
    assert len(readers) == 1 and readers[0] is not current_thread()
    dialog.trips.insert.assert_called_once()
    assert dialog.trips.insert.call_args.kwargs["values"][0] == "2026-12-15 15:06:40.023"
    dialog.path = tmp_path / "missing.sqlite3"
    dialog.trips.get_children.return_value = ("prior",)
    refresh()
    dialog.trips.delete.assert_called_with("prior")
    dialog.trip_status.set.assert_called_with("Trip history unavailable.")
    assert not dialog.path.exists()
