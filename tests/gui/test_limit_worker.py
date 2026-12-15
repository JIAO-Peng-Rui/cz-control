"""A newly observed safety fault discards old moves but preserves Stop."""

from decimal import Decimal
from queue import Queue
from threading import Event

import pytest

from cz_control.devices.translation.limit_safety import LimitStatus
from cz_control.gui.runtime import DeviceWorker, TranslationSnapshot


@pytest.mark.parametrize('fault_mode', ['latched', 'communication', 'directional'])
def test_fault_cancels_pending_moves_without_discarding_stop(fault_mode):
    entered, release, stopped = Event(), Event(), Event()
    events, moves = Queue(), []

    def poll(_device):
        entered.set()
        assert release.wait(2)
        if fault_mode == 'communication':
            raise TimeoutError('cable disconnected')
        if fault_mode == 'directional':
            return TranslationSnapshot(Decimal(0), Decimal(0), 0,
                                       limit_status=LimitStatus(configured=True, ready=True, lower=True,
                                                                trip_sequence=1, last_limit='lower'))
        return TranslationSnapshot(Decimal(0), Decimal(0), 84,
                                   limit_status=LimitStatus(latched=True, fault_code=84))

    worker = DeviceWorker('translation', object(), poll, events, interval_seconds=0.01)
    worker.start()
    try:
        assert entered.wait(2)
        worker.submit('old move', lambda _: moves.append('unsafe'))
        worker.submit('stop', lambda _: stopped.set(), always_run=True)
        release.set()
        assert stopped.wait(2)
    finally:
        release.set()
        worker.stop()
    assert moves == []
    reported = []
    while not events.empty():
        reported.append(events.get_nowait())
    assert any(event.kind == 'cancelled' and event.payload == 'old move' for event in reported)


def test_repeated_identical_poll_errors_are_reported_once_until_feedback_recovers():
    events, complete = Queue(), Event()
    polls = 0

    def poll(_device):
        nonlocal polls
        polls += 1
        if polls == 7:
            complete.set()
        if polls == 4:
            return TranslationSnapshot(Decimal(0), Decimal(0), 0)
        raise TimeoutError('same disconnected cable')

    worker = DeviceWorker('translation', object(), poll, events, interval_seconds=.001)
    worker.start()
    try:
        assert complete.wait(2)
    finally:
        worker.stop()
    messages = []
    while not events.empty():
        messages.append(events.get_nowait())
    assert sum(event.kind == 'error' for event in messages) == 2
