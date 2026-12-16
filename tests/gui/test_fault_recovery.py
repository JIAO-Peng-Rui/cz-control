"""The recovery rule on its own: no generator, no runtime, no clock but the argument."""

from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from cz_control.gui.fault_recovery import ControlState, FaultRecovery, Step

COOLING = SimpleNamespace(count=1, function_number=519, fault_number=50)
CLEAR = SimpleNamespace(count=0, function_number=500, fault_number=0)
STATE = ControlState(True, D(8), D(10), D(3600), D("8.01"))


def rule(**kwargs):
    return FaultRecovery({(519, 50)}, **kwargs)


def tripped(recovery, when=0.0):
    recovery.remember(STATE, when, "Generator fault 519/50 (power supply cooling flow)")


def test_fifteen_restart_attempts_two_seconds_apart_then_nothing_more():
    recovery = rule()
    tripped(recovery)
    steps = []
    for second in range(0, 60):
        step = recovery.next_step(COOLING, float(second))
        steps.append(step)
        if step is Step.RESTART and recovery.failed("still reported"):
            cause = recovery.stop(float(second), cleared=False)
    attempts = [second for second, step in enumerate(steps) if step is Step.RESTART]
    assert attempts == list(range(0, 30, 2))
    assert set(steps[1:29:2]) == {Step.WAIT} and set(steps[29:]) == {Step.NONE}
    assert "not cleared by 15 automatic attempts over 28 s" in cause and "cooling water" in cause
    assert recovery.stopped and not recovery.retrying and recovery.count == 0


def test_first_success_ends_the_retries_and_hands_back_the_saved_request():
    recovery = rule()
    tripped(recovery)
    assert recovery.next_step(COOLING, 0.0) is Step.RESTART and not recovery.failed("still reported")
    assert recovery.next_step(COOLING, 1.0) is Step.WAIT
    assert recovery.next_step(COOLING, 2.0) is Step.RESTART and recovery.saved is STATE
    recovery.restarted(2.0, "restored")
    assert recovery.count == 1 and "attempt 2 of 15" in recovery.note and not recovery.retrying
    assert recovery.next_step(CLEAR, 3.0) is Step.NONE


def test_poll_jitter_does_not_push_an_attempt_to_the_following_poll():
    recovery = rule()
    tripped(recovery)
    assert recovery.next_step(COOLING, 0.06) is Step.RESTART
    recovery.failed("still reported")
    assert recovery.next_step(COOLING, 1.02) is Step.WAIT
    assert recovery.next_step(COOLING, 1.98) is Step.RESTART     # 0.08 s early, still on schedule


def test_output_not_on_gets_reset_only_and_the_same_limit():
    recovery = rule()
    steps = [recovery.next_step(COOLING, float(second)) for second in range(0, 60)]
    assert steps.count(Step.RESET) == 15 and Step.RESTART not in steps
    assert recovery.next_step(CLEAR, 60.0) is Step.NONE
    assert recovery.next_step(COOLING, 61.0) is Step.RESET       # a new episode gets its own attempts


def test_stopped_episode_ends_only_when_the_fault_has_cleared():
    recovery = rule(attempts=1)
    tripped(recovery)
    assert recovery.next_step(COOLING, 0.0) is Step.RESTART and recovery.failed("still reported")
    recovery.stop(0.0, cleared=False)
    recovery.cancel("Output OFF")                                 # operator action does not re-arm it
    assert recovery.next_step(COOLING, 5.0) is Step.NONE
    assert recovery.next_step(CLEAR, 6.0) is Step.NONE and not recovery.stopped
    tripped(recovery, 7.0)
    assert recovery.next_step(COOLING, 7.0) is Step.RESTART


@pytest.mark.parametrize("fault", [(1, 519, 51), (2, 519, 50), (0, 519, 50)])
def test_other_or_multiple_faults_are_never_reset(fault):
    other = SimpleNamespace(count=fault[0], function_number=fault[1], fault_number=fault[2])
    recovery = rule()
    tripped(recovery)
    assert recovery.next_step(other, 0.0) is Step.NONE
    assert recovery.next_step(COOLING, 1.0) is Step.RESTART and not recovery.failed("still reported")
    assert recovery.next_step(other, 2.0) is Step.HAND_OVER and not recovery.retrying


def test_an_old_or_unrelated_trip_is_not_restarted():
    recovery = rule()
    recovery.remember(STATE, 0.0, "UDC feedback cycle interrupted")
    assert recovery.next_step(COOLING, 1.0) is Step.RESET
    late = rule()
    late.remember(STATE, 0.0, "Generator power output stopped unexpectedly")
    assert late.next_step(COOLING, 11.0) is Step.RESET
    linked = rule()
    linked.remember(STATE, 0.0, "Generator power output stopped unexpectedly")
    assert linked.next_step(COOLING, 1.0) is Step.RESTART


def test_invalid_limits_are_rejected():
    with pytest.raises(ValueError):
        rule(attempts=0)
    with pytest.raises(ValueError):
        rule(retry_seconds=-1)
