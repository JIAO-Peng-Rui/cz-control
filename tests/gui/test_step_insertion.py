"""Clock-driven Step-mode tests; these never connect to hardware or sleep."""

from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from cz_control.devices.translation import SimulatedTranslationController, TranslationSafetyError
from cz_control.gui.runtime import poll_translation
from cz_control.gui.step_insertion import (
    StepPermit, TranslationRuntime, build_step_plan,
)


D = Decimal


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class Axis:
    def __init__(self):
        self.position = D(0)
        self.velocity = D(0)
        self.error = 0
        self.moves = []
        self.stops = 0
        self.read_failure = self.stop_failure = False

    def read_position(self):
        if self.read_failure:
            raise TimeoutError("connection lost")
        return SimpleNamespace(mm=self.position)

    def read_velocity(self):
        return SimpleNamespace(mm_per_min=self.velocity)

    def read_error(self):
        return self.error

    def verify_configuration(self):
        return None

    def move_to_mm(self, target, speed, **kwargs):
        self.moves.append((target, speed))
        self.velocity = -speed

    def stop(self):
        self.stops += 1
        if self.stop_failure:
            raise TimeoutError("stop unacknowledged")
        self.velocity = D(0)


def started(target="-25", speed="10"):
    clock, axis = Clock(), Axis()
    runtime = TranslationRuntime(axis, D(-300), D(20), monotonic=clock)
    plan = runtime.prepare_step_plan(D(target), D(speed))
    permit = StepPermit(clock())
    runtime.start_step(plan, permit)
    return runtime, axis, clock, permit


def tick(runtime, clock, permit, seconds=1):
    clock.now += seconds
    permit.heartbeat(clock())
    return runtime.poll_feedback()


def arrive(runtime, axis, clock, permit, position):
    axis.position, axis.velocity = D(position), D(0)
    tick(runtime, clock, permit)
    tick(runtime, clock, permit)


def wait_until_next_move(runtime, clock, permit):
    # Poll during the pause; don't skip the feedback watchdog.
    for _ in range(90):
        tick(runtime, clock, permit)


def test_plan_is_downward_and_final_move_is_shortened():
    plan = build_step_plan(D(0), D(-25), D(10), D(-300), D(20))
    assert plan.waypoints == (D(-10), D(-20), D(-25))
    assert plan.estimated_seconds == pytest.approx(330, abs=0.001)  # Quantized speed adds <1 ms.


@pytest.mark.parametrize("start,target,speed,minimum,maximum", [
    (0, 1, 10, -300, 20), (0, 0, 10, -300, 20),
    (0, -301, 10, -300, 20), (21, -10, 10, -300, 20),
    (0, -10, 0, -300, 20), (0, -10, 121, -300, 20),
    (0, "NaN", 10, -300, 20), (0, -10, "Infinity", -300, 20),
])
def test_unsafe_plan_is_rejected_without_commands(start, target, speed, minimum, maximum):
    with pytest.raises(TranslationSafetyError):
        build_step_plan(D(start), D(target), D(speed), D(minimum), D(maximum))


def test_prepare_only_reads_and_start_rechecks_position_after_confirmation():
    clock, axis = Clock(), Axis()
    runtime = TranslationRuntime(axis, D(-300), D(20), monotonic=clock)
    plan = runtime.prepare_step_plan(D(-25), D(10))
    assert not axis.moves
    axis.position = D(-1)

    with pytest.raises(TranslationSafetyError, match="changed"):
        runtime.start_step(plan, StepPermit(clock()))
    assert not axis.moves


def test_sequence_waits_for_two_stationary_arrival_samples_then_full_90_seconds():
    runtime, axis, clock, permit = started()
    assert [target for target, _speed in axis.moves] == [D(-10)]
    # Passing time while still moving never starts the dwell countdown.
    for _ in range(20):
        tick(runtime, clock, permit)
    assert runtime.step_progress.phase == "moving"
    assert runtime.step_progress.completed == 0
    axis.position = D(-10)
    tick(runtime, clock, permit)  # At target, but still reports nonzero velocity.
    assert runtime.step_progress.phase == "moving"
    axis.velocity = D(0)
    tick(runtime, clock, permit)
    assert runtime.step_progress.phase == "moving"
    tick(runtime, clock, permit)
    assert runtime.step_progress.phase == "waiting"
    assert runtime.step_progress.wait_seconds == 90
    for _ in range(89):
        tick(runtime, clock, permit)
    assert len(axis.moves) == 1
    assert runtime.step_progress.wait_seconds == 1
    tick(runtime, clock, permit)
    assert [target for target, _speed in axis.moves] == [D(-10), D(-20)]
    arrive(runtime, axis, clock, permit, -20)
    wait_until_next_move(runtime, clock, permit)
    assert axis.moves[-1][0] == D(-25)
    arrive(runtime, axis, clock, permit, -25)
    assert runtime.step_progress.phase == "complete"
    assert runtime.step_progress.completed == 3
    assert runtime.step_progress.wait_seconds == 0


@pytest.mark.parametrize("when", ["moving", "waiting"])
def test_stop_cancels_all_remaining_steps_without_resuming(when):
    runtime, axis, clock, permit = started()
    if when == "waiting":
        arrive(runtime, axis, clock, permit, -10)
    runtime.stop_step_sequence()
    count = len(axis.moves)
    for _ in range(200):
        tick(runtime, clock, permit)
    assert len(axis.moves) == count
    assert runtime.step_progress.phase == "stopped"
    assert axis.stops == 1


def test_cancelled_queued_start_never_moves():
    clock, axis = Clock(), Axis()
    runtime = TranslationRuntime(axis, D(-300), D(20), monotonic=clock)
    plan = runtime.prepare_step_plan(D(-25), D(10))
    permit = StepPermit(clock())
    permit.cancelled.set()
    with pytest.raises(TranslationSafetyError, match="cancelled"):
        runtime.start_step(plan, permit)
    assert not axis.moves


@pytest.mark.parametrize("failure", ["error", "upward", "overshoot", "range", "feedback", "heartbeat", "poll-gap"])
def test_faults_cancel_sequence_and_attempt_stop(failure):
    runtime, axis, clock, permit = started()
    if failure == "error":
        axis.error = 22
    elif failure == "upward":
        axis.velocity = D(1)
    elif failure == "overshoot":
        axis.position = D(-11)
    elif failure == "range":
        axis.position = D(-301)
    elif failure == "feedback":
        axis.read_failure = True
    elif failure == "heartbeat":
        clock.now = 6
    elif failure == "poll-gap":
        clock.now = 6
        permit.heartbeat(clock())
    with pytest.raises(TranslationSafetyError):
        runtime.poll_feedback()
    assert not runtime.active
    assert runtime.step_progress.phase == "fault"
    assert axis.stops == 1
    assert len(axis.moves) == 1
    axis.read_failure, axis.error = False, 0
    for _ in range(100):
        tick(runtime, clock, permit)
    assert len(axis.moves) == 1


def test_stop_failure_is_reported_and_remaining_steps_are_still_cancelled():
    runtime, axis, clock, permit = started()
    axis.read_failure = axis.stop_failure = True
    with pytest.raises(TranslationSafetyError, match="STOP NOT CONFIRMED"):
        runtime.poll_feedback()
    assert not runtime.active
    assert permit.cancelled.is_set()


def test_external_movement_during_pause_aborts_instead_of_next_step():
    runtime, axis, clock, permit = started()
    arrive(runtime, axis, clock, permit, -10)
    axis.position = D(-9)
    with pytest.raises(TranslationSafetyError, match="stationary pause|Position increased"):
        tick(runtime, clock, permit)
    assert runtime.step_progress.phase == "fault"
    assert len(axis.moves) == 1


def test_move_timeout_cancels_instead_of_reissuing_move():
    runtime, axis, clock, permit = started(speed="120")
    with pytest.raises(TranslationSafetyError, match="timed out"):
        for _ in range(40):
            tick(runtime, clock, permit)
    assert len(axis.moves) == 1


def test_manual_commands_and_reference_change_are_blocked_during_sequence():
    runtime, axis, clock, permit = started()
    for operation in (
        lambda: runtime.move_to_mm(D(0), D(10)),
        lambda: runtime.start_velocity(D(10)),
        lambda: runtime.set_reference_mm(D(0)),
    ):
        with pytest.raises(TranslationSafetyError, match="Stop the Step"):
            operation()
    assert len(axis.moves) == 1


def test_one_mm_per_min_quantization_is_accepted_and_final_target_is_quantized():
    runtime, axis, clock, permit = started(target="-0.000003", speed="1")
    assert axis.moves[0][1] < D(1)
    assert runtime.step_progress.target_mm == D("-0.00000390625")


def test_demo_axis_moves_over_time_and_stops_at_waypoint():
    clock = Clock()
    axis = SimulatedTranslationController(monotonic=clock)
    runtime = TranslationRuntime(axis, D(-300), D(20), monotonic=clock)
    plan = runtime.prepare_step_plan(D(-10), D(60))
    permit = StepPermit(clock())
    runtime.start_step(plan, permit)
    assert axis.read_position().mm == 0
    clock.now = 5
    permit.heartbeat(clock())
    reading = poll_translation(runtime)
    assert reading.position_mm == D(-5)
    clock.now = 10
    permit.heartbeat(clock())
    poll_translation(runtime)
    assert axis.read_position().mm == D(-10)
    tick(runtime, clock, permit)
    assert runtime.step_progress.phase == "complete"


def test_changed_limits_after_confirmation_block_start():
    clock, axis = Clock(), Axis()
    runtime = TranslationRuntime(axis, D(-300), D(20), monotonic=clock)
    plan = runtime.prepare_step_plan(D(-25), D(10))
    runtime.minimum = D(-250)
    with pytest.raises(TranslationSafetyError, match="changed"):
        runtime.start_step(plan, StepPermit(clock()))
    assert not axis.moves


def test_tampered_waypoints_are_rejected_before_any_move():
    clock, axis = Clock(), Axis()
    runtime = TranslationRuntime(axis, D(-300), D(20), monotonic=clock)
    plan = runtime.prepare_step_plan(D(-25), D(10))
    tampered = replace(plan, waypoints=(D(-25),))
    with pytest.raises(TranslationSafetyError, match="changed"):
        runtime.start_step(tampered, StepPermit(clock()))
    assert not axis.moves


@pytest.mark.parametrize("moving,error", [(True, 0), (False, 22)])
def test_setup_rejects_moving_or_faulted_axis_without_changing_it(moving, error):
    axis = Axis()
    axis.velocity = D(-10) if moving else D(0)
    axis.error = error
    runtime = TranslationRuntime(axis, D(-300), D(20))
    with pytest.raises(TranslationSafetyError, match="stopped axis"):
        runtime.prepare_step_plan(D(-25), D(10))
    assert not axis.moves
    assert axis.stops == 0


def test_runtime_close_stops_active_sequence_and_closes_transport():
    runtime, axis, clock, permit = started()
    closed = []
    axis.close = lambda: closed.append(True)
    runtime.close()
    assert not runtime.active
    assert axis.stops == 1
    assert closed == [True]
    assert permit.cancelled.is_set()


def test_cancellation_signal_stops_before_advancing_waiting_sequence():
    runtime, axis, clock, permit = started()
    arrive(runtime, axis, clock, permit, -10)
    permit.cancelled.set()
    tick(runtime, clock, permit)
    assert runtime.step_progress.phase == "stopped"
    assert len(axis.moves) == 1


@pytest.mark.parametrize("change", ["position", "speed"])
def test_unexpected_reference_jump_or_speed_change_cancels_step(change):
    runtime, axis, clock, permit = started()
    if change == "position":
        axis.position = D(1)
    else:
        axis.velocity = D(-20)
    with pytest.raises(TranslationSafetyError):
        tick(runtime, clock, permit)
    assert not runtime.active
    assert axis.stops == 1


def test_demo_runtime_rebases_its_local_limits_when_reference_changes():
    axis = SimulatedTranslationController()
    runtime = TranslationRuntime(axis, D(-300), D(20))

    update = runtime.set_reference_mm(D(10))

    assert (update.minimum_position_mm, update.maximum_position_mm) == (D(-290), D(30))
    assert runtime.prepare_step_plan(D(0), D(1)).waypoints == (D(0),)


def test_heartbeat_newer_than_captured_worker_time_does_not_false_abort():
    permit = StepPermit(0)
    permit.heartbeat(1.001)
    assert permit.is_responsive(1.0)


def test_queued_approval_expires_even_if_gui_heartbeat_resumes_after_sleep():
    clock, axis = Clock(), Axis()
    runtime = TranslationRuntime(axis, D(-300), D(20), monotonic=clock)
    plan = runtime.prepare_step_plan(D(-25), D(10))
    permit = StepPermit(clock())
    clock.now = 6
    permit.heartbeat(clock())
    with pytest.raises(TranslationSafetyError, match="expired"):
        runtime.start_step(plan, permit)
    assert not axis.moves
