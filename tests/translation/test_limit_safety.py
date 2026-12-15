"""Stateful motor/clock tests. No hardware or GUI display is accessed."""

from dataclasses import replace
from decimal import Decimal
import json

import pytest

from cz_control.devices.translation import (
    MotionProfile, TranslationController, TranslationControllerError,
    TranslationSafetyError, TranslationSafetySettings,
)
from cz_control.devices.translation.limit_safety import (
    EXPECTED_INPUTS, GuardedTranslationAxis, LimitConfiguration, LimitProfile,
    load_profile, save_profile,
)
from cz_control.gui.runtime import poll_translation
from cz_control.gui.step_insertion import StepPermit, TranslationRuntime


D = Decimal


class Motor:
    def __init__(self):
        self.registers = dict(PN="LMDCE423", VR="LMDCM 5.017, Hw: 2.8", SN="00012834",
                              LM="1", AS="0", MS="256", EE="0", EF="0", ER="0",
                              P="0", V="0", I2="0", I3="0", VI="70", VM="853333", D="1706526")
        self.inputs = {2: (2, 0, 1), 3: (3, 0, 1)}
        self.calls = []
        self.saved = 0
        self.failed = False
        self.closed = False

    def transact(self, commands, query):
        self.calls.append((commands, query))
        if self.failed:
            raise TimeoutError("cable unplugged")
        for command in commands:
            if command.startswith("IS="):
                values = tuple(map(int, command[3:].split(',')))
                self.inputs[values[0]] = values
            elif command.startswith("SL "):
                self.registers['V'] = command[3:]
            elif command.startswith(('MA ', 'MR ')):
                target = int(command[3:]) + (int(self.registers['P']) if command.startswith('MR ') else 0)
                sign = 1 if target > int(self.registers['P']) else -1
                self.registers['V'] = str(sign * int(self.registers['VM']))
            elif command == 'S':
                self.saved += 1
            else:
                key, value = command.split('=')
                self.registers[key] = value
                if key == 'ER' and value == '0':
                    self.registers['EF'] = '0'
        key = query.removeprefix('PR ')
        if key.startswith('IS,'):
            return 'IS = ' + ', '.join(map(str, self.inputs[int(key[3:])]))
        value = self.registers[key]
        if key == 'ER':
            self.registers['EF'] = '0'  # Real controller acknowledges EF on read.
        return value

    def close(self):
        self.closed = True

    @property
    def writes(self):
        return [command for commands, _ in self.calls for command in commands]

    def press(self, side, *, stop=False):
        self.registers['I2' if side == 'upper' else 'I3'] = '1'
        if stop:
            self.registers.update(EF='1', ER='84' if side == 'upper' else '83', V='0')

    def release(self, side):
        self.registers['I2' if side == 'upper' else 'I3'] = '0'


class Clock:
    now = 0.

    def __call__(self):
        return self.now


def make_guard(tmp_path, *, writable=True, saved=False, auto_load=False):
    # Legacy tests below deliberately exercise the optional strict commissioning
    # path. Automatic startup acceptance is covered separately at the end.
    motor, clock = Motor(), Clock()
    path = tmp_path / 'safety.json'
    if saved:
        config = LimitConfiguration('LMDCE423', motor.registers['SN'], motor.registers['VR'],
                                    EXPECTED_INPUTS, 1, 0, 256, 0)
        save_profile(path, LimitProfile(1, config, '2026-11-04T12:00:00Z',
                                       ('upper', 'lower'), ('upper', 'lower'), {}))
        motor.inputs = {v[0]: v for v in EXPECTED_INPUTS}
    guard = GuardedTranslationAxis(TranslationController(motor, TranslationSafetySettings(D(-300), D(20))),
                                   path=path, writes_enabled=writable, monotonic=clock,
                                   auto_load_defaults=auto_load)
    return guard, motor, clock


def stationary_tests(guard, motor):
    for side in ('upper', 'lower'):
        guard.begin_limit_test(side)
        motor.press(side)
        guard.refresh_limits()
        motor.release(side)
        guard.refresh_limits()
        guard.acknowledge_limits()


def stopping_tests(guard, motor):
    for side in ('upper', 'lower'):
        guard.begin_limit_test(side, motion=True)
        motor.press(side, stop=True)
        guard.refresh_limits()
        motor.release(side)
        guard.acknowledge_limits()


def test_uncommissioned_motion_calibration_and_reference_are_locked(tmp_path):
    guard, motor, _ = make_guard(tmp_path)
    for action in (lambda: guard.move_to_mm(-1, 10, profile=MotionProfile.SETUP),
                   lambda: guard.start_velocity(120, profile=MotionProfile.SETUP),
                   lambda: guard.set_reference_mm(0), guard.verify_configuration):
        with pytest.raises(TranslationSafetyError):
            action()
    assert motor.writes == []
    assert not guard.status.ready


def test_full_commissioning_requires_real_signal_transitions_and_observed_controller_stops(tmp_path):
    guard, motor, _ = make_guard(tmp_path)
    configured = guard.configure_limits()
    assert configured.configured and not configured.ready
    assert motor.writes == ['IS=2,3,1', 'IS=3,2,1', 'LM=1']
    with pytest.raises(TranslationSafetyError):
        guard.save_limit_setup()
    stationary_tests(guard, motor)
    assert not guard.status.ready
    before = list(motor.writes)
    stopping_tests(guard, motor)
    # Expected switch stops happened inside the simulated motor, not by host SL.
    assert not any(cmd == 'SL 0' for cmd in motor.writes[len(before):])
    status = guard.save_limit_setup()
    assert status.ready and motor.saved == 1
    profile = load_profile(guard.path)
    assert profile.configuration.serial == motor.registers['SN']
    assert set(profile.stopping_tests) == {'upper', 'lower'}
    assert profile.previous_configuration['inputs'] == [[2, 0, 1], [3, 0, 1]]
    assert not any(cmd.startswith(('P=', 'IS=4')) for cmd in motor.writes)
    guard.move_to_mm(-1, 10, profile=MotionProfile.SETUP)
    assert any(cmd == 'MA 512000' for cmd in motor.writes)


def test_saved_profile_is_checked_without_rewriting_motor_at_connection(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    assert guard.refresh_limits().ready
    assert motor.writes == []


@pytest.mark.parametrize('change', ['serial', 'firmware', 'polarity', 'mode', 'torque', 'encoder', 'resolution'])
def test_identity_and_configuration_mismatches_block_all_normal_motion(tmp_path, change):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    if change == 'polarity':
        motor.inputs[2] = (2, 3, 0)
    else:
        key, value = {'serial': ('SN', 'other-motor'), 'firmware': ('VR', 'LMDCM 5.018, Hw: 2.8'),
                      'mode': ('LM', '4'), 'torque': ('AS', '3'), 'encoder': ('EE', '1'),
                      'resolution': ('MS', '128')}[change]
        motor.registers[key] = value
    assert not guard.refresh_limits().ready
    with pytest.raises(TranslationSafetyError):
        guard.start_velocity(120, profile=MotionProfile.SETUP)
    assert motor.writes == []


def test_post_connection_drift_stops_and_latches_until_explicit_acknowledgement(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    assert guard.refresh_limits().ready
    motor.registers['LM'] = '4'
    status = guard.refresh_limits()
    assert status.latched and not status.ready and 'SL 0' in motor.writes
    motor.registers['LM'] = '1'
    assert not guard.refresh_limits().ready
    assert guard.acknowledge_limits().ready


def test_upper_trip_blocks_up_then_automatically_clears_after_release(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    guard.refresh_limits()
    motor.press('upper', stop=True)
    assert guard.read_error() == 0
    assert guard.status.upper and guard.status.fault_code == 84 and not guard.status.latched
    before = len(motor.writes)
    for _ in range(3):
        with pytest.raises(TranslationSafetyError):
            guard.move_to_mm(1, 10, profile=MotionProfile.SETUP)
    assert not any(cmd.startswith('MA') for cmd in motor.writes[before:])
    motor.release('upper')
    assert guard.refresh_limits().ready
    assert not guard.status.latched and guard.status.fault_code == 0
    assert 'ER=0' in motor.writes
    guard.move_to_mm(1, 10, profile=MotionProfile.SETUP)
    assert motor.writes[-1] == 'MA -512000'


def test_explicit_bounded_recovery_is_only_away_from_active_limit(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    guard.refresh_limits()
    motor.press('upper', stop=True)
    guard.refresh_limits()
    with pytest.raises(TranslationSafetyError):
        guard.recover_from_limit(1)
    guard.recover_from_limit(-1)
    assert 'ER=0' in motor.writes and 'MA 102400' in motor.writes
    assert int(motor.registers['VM']) == 8533
    start = len(motor.writes)
    guard.refresh_limits()  # Downward retreat is not stopped by the upper switch.
    assert 'SL 0' not in motor.writes[start:]
    motor.release('upper')
    motor.registers['V'] = '0'
    assert guard.refresh_limits().ready


def test_both_switches_active_blocks_recovery(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    motor.press('upper'); motor.press('lower')
    for direction in (-1, 1):
        with pytest.raises(TranslationSafetyError, match='Both limits'):
            guard.recover_from_limit(direction)
    assert not any(cmd.startswith('MA') for cmd in motor.writes)


def test_monitor_only_never_writes_including_on_trip(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True, writable=False)
    guard.refresh_limits()
    motor.press('lower', stop=True)
    guard.refresh_limits()
    for action in (guard.configure_limits, guard.acknowledge_limits, guard.save_limit_setup, guard.stop):
        if action == guard.stop:
            action()
        else:
            with pytest.raises(TranslationSafetyError): action()
    assert motor.writes == []


def test_manual_stop_does_not_count_as_successful_controller_stop(tmp_path):
    guard, motor, clock = make_guard(tmp_path)
    guard.configure_limits(); stationary_tests(guard, motor)
    guard.begin_limit_test('upper', motion=True)
    guard.cancel_limit_test()
    assert not guard.status.stopping_tests
    guard.begin_limit_test('upper', motion=True)
    clock.now += 6
    status = guard.refresh_limits()
    assert status.latched and not status.stopping_tests
    assert 'NOT passed' in status.reason and 'SL 0' in motor.writes


def test_wrong_switch_during_test_aborts_and_invalidates_candidate(tmp_path):
    guard, motor, _ = make_guard(tmp_path)
    guard.configure_limits()
    guard.begin_limit_test('upper')
    motor.press('lower')
    with pytest.raises(TranslationSafetyError, match='wrong switch'):
        guard.refresh_limits()
    assert guard._candidate is None and not guard.status.ready


def test_communication_loss_blocks_reconnection_until_ack(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    guard.refresh_limits()
    motor.failed = True
    with pytest.raises(TimeoutError): guard.refresh_limits()
    assert not guard.status.ready and guard.status.latched
    motor.failed = False
    assert not guard.refresh_limits().ready
    assert guard.acknowledge_limits().ready


def test_limit_during_step_wait_cancels_sequence_without_any_next_waypoint(tmp_path):
    guard, motor, clock = make_guard(tmp_path, saved=True)
    runtime = TranslationRuntime(guard, D(-300), D(20), monotonic=clock)
    plan = runtime.prepare_step_plan(D(-25), D(10))
    permit = StepPermit(clock())
    runtime.start_step(plan, permit)
    motor.registers.update(P='5120000', V='0')
    for _ in range(2):
        clock.now += 1; permit.heartbeat(clock()); poll_translation(runtime)
    assert runtime.step_progress.phase == 'waiting'
    motor.press('lower', stop=True)
    with pytest.raises(TranslationSafetyError): poll_translation(runtime)
    assert runtime.step_progress.phase == 'fault' and permit.cancelled.is_set()
    assert sum(cmd.startswith('MA') for cmd in motor.writes) == 1


def test_driver_stop_does_not_clear_error_or_require_fault_free_axis():
    motor = Motor(); motor.registers.update(EF='1', ER='84', V='20')
    TranslationController(motor).stop()
    assert motor.registers['EF'] == '1' and motor.registers['ER'] == '84'
    assert motor.calls == [(('SL 0',), 'PR V')]


def test_driver_rejects_pending_fault_before_transmitting_motion():
    motor = Motor(); motor.registers.update(EF='1', ER='83')
    axis = TranslationController(motor)
    with pytest.raises(TranslationControllerError) as failure:
        axis.start_velocity(1, profile=MotionProfile.SETUP)
    assert failure.value.code == 83
    assert motor.writes == []


def test_invalid_saved_profile_fails_closed(tmp_path):
    guard, motor, _ = make_guard(tmp_path)
    guard.path.write_text('{"schema": 1}')
    guarded = GuardedTranslationAxis(guard.axis, path=guard.path, writes_enabled=True)
    assert not guarded.refresh_limits().ready
    with pytest.raises(TranslationSafetyError): guarded.verify_configuration()


def test_corrupt_identity_field_in_saved_profile_blocks_motion_without_crashing_startup(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    data = json.loads(guard.path.read_text())
    data['configuration']['part'] = 123
    guard.path.write_text(json.dumps(data))
    guarded = GuardedTranslationAxis(guard.axis, path=guard.path, writes_enabled=True)
    assert not guarded.refresh_limits().ready


def test_profile_save_failure_never_unlocks_normal_motion(tmp_path, monkeypatch):
    from cz_control.devices.translation import limit_safety
    guard, motor, _ = make_guard(tmp_path)
    guard.configure_limits(); stationary_tests(guard, motor); stopping_tests(guard, motor)
    monkeypatch.setattr(limit_safety, 'save_profile', lambda *_: (_ for _ in ()).throw(OSError('disk full')))
    with pytest.raises(OSError): guard.save_limit_setup()
    assert motor.saved == 1 and not guard.refresh_limits().ready


def test_recommissioning_existing_profile_keeps_motion_locked_until_tests_and_save(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    assert guard.refresh_limits().ready
    guard.configure_limits()
    assert not guard.refresh_limits().ready
    with pytest.raises(TranslationSafetyError): guard.verify_configuration()


def test_configuration_confirmation_is_bound_to_reviewed_motor_identity(tmp_path):
    guard, motor, _ = make_guard(tmp_path)
    with pytest.raises(TranslationSafetyError, match='identity changed'):
        guard.configure_limits(expected_identity=('LMDCE423', 'other-motor', motor.registers['VR']))
    assert motor.writes == []


def test_motion_test_feedback_failure_attempts_stop_and_invalidates_test(tmp_path):
    guard, motor, _ = make_guard(tmp_path)
    guard.configure_limits(); stationary_tests(guard, motor)
    guard.begin_limit_test('upper', motion=True)
    motor.failed = True
    with pytest.raises(TimeoutError): guard.refresh_limits()
    assert motor.calls[-1] == (('SL 0',), 'PR V')
    assert not guard.status.ready and guard._candidate is None


def test_nonlimit_error_cannot_be_overwritten_by_a_switch_and_recovered(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    motor.registers.update(EF='1', ER='22')
    guard.refresh_limits()
    motor.press('upper')
    assert guard.refresh_limits().fault_code == 22
    with pytest.raises(TranslationSafetyError): guard.recover_from_limit(-1)


def test_late_stationary_feedback_does_not_falsely_pass_a_timed_out_stop_test(tmp_path):
    guard, motor, clock = make_guard(tmp_path)
    guard.configure_limits(); stationary_tests(guard, motor)
    guard.begin_limit_test('upper', motion=True)
    motor.press('upper', stop=True)
    clock.now += 6
    assert not guard.refresh_limits().stopping_tests
    assert 'NOT passed' in guard.status.reason


def test_stop_cancel_also_stops_a_bounded_recovery(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    motor.press('upper', stop=True)
    guard.refresh_limits()
    guard.recover_from_limit(-1)
    assert motor.registers['V'] != '0'
    guard.cancel_limit_test()
    assert motor.registers['V'] == '0'
    assert guard.status.upper and not guard.status.latched


def test_default_startup_loads_agreed_settings_without_motion_or_fabricated_tests(tmp_path):
    strict, motor, clock = make_guard(tmp_path)
    motor.registers['P'] = '14635331'
    guard = GuardedTranslationAxis(strict.axis, path=strict.path, writes_enabled=True, monotonic=clock)
    status = guard.refresh_limits()
    assert status.ready and status.profile_basis == 'operator_accepted'
    assert motor.writes == ['IS=2,3,1', 'IS=3,2,1', 'LM=1']
    assert motor.registers['P'] == '14635331'
    assert motor.saved == 0
    profile = load_profile(guard.path)
    assert profile.schema == 2 and profile.adopted_at
    assert profile.commissioned_at == ''
    assert profile.stationary_tests == profile.stopping_tests == ()
    assert profile.previous_configuration['inputs'] == [[2, 0, 1], [3, 0, 1]]
    for _ in range(4):
        assert guard.refresh_limits().ready
    assert len(motor.writes) == 3


def test_matching_agreed_configuration_is_adopted_without_motor_writes(tmp_path):
    guard, motor, _ = make_guard(tmp_path, auto_load=True)
    motor.inputs = {value[0]: value for value in EXPECTED_INPUTS}
    assert guard.refresh_limits().ready
    assert motor.writes == []
    assert load_profile(guard.path).basis == 'operator_accepted'


def test_accepted_profile_reconnects_without_tests_or_configuration_writes(tmp_path):
    guard, motor, _ = make_guard(tmp_path, auto_load=True)
    guard.refresh_limits()
    motor.calls.clear()
    reconnected = GuardedTranslationAxis(guard.axis, path=guard.path, writes_enabled=True)
    assert reconnected.refresh_limits().ready
    assert motor.writes == []
    assert reconnected.profile.basis == 'operator_accepted'


def test_known_motor_lost_assignments_are_restored_without_erasing_test_history(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True, auto_load=True)
    original = guard.profile
    motor.inputs = {2: (2, 0, 1), 3: (3, 0, 1)}
    motor.registers['LM'] = '4'
    assert guard.refresh_limits().ready
    assert motor.writes == ['IS=2,3,1', 'IS=3,2,1', 'LM=1']
    assert guard.profile == original
    assert guard.profile.basis == 'tested'


def test_readonly_session_never_loads_missing_assignments_into_motor(tmp_path):
    guard, motor, _ = make_guard(tmp_path, writable=False, auto_load=True)
    status = guard.refresh_limits()
    assert not status.ready and 'physical controls allowed' in status.reason
    assert motor.writes == [] and not guard.path.exists()


def test_readonly_session_can_validate_already_correct_settings_without_motor_writes(tmp_path):
    guard, motor, _ = make_guard(tmp_path, writable=False, auto_load=True)
    motor.inputs = {value[0]: value for value in EXPECTED_INPUTS}
    assert guard.refresh_limits().ready
    assert motor.writes == []
    with pytest.raises(TranslationSafetyError, match='controls unlocked'):
        guard.start_velocity(1, profile=MotionProfile.SETUP)


@pytest.mark.parametrize('key,value', [('AS', '3'), ('MS', '128'), ('EE', '1')])
def test_automatic_load_never_changes_calibrated_motion_units(tmp_path, key, value):
    guard, motor, _ = make_guard(tmp_path, auto_load=True)
    motor.registers[key] = value
    assert not guard.refresh_limits().ready
    assert motor.writes == []


@pytest.mark.parametrize('key,value', [('SN', 'different-motor'), ('VR', 'LMDCM 5.018, Hw: 2.8')])
def test_automatic_restore_does_not_rebind_saved_identity(tmp_path, key, value):
    guard, motor, _ = make_guard(tmp_path, saved=True, auto_load=True)
    motor.registers[key] = value
    motor.inputs[2] = (2, 0, 1)
    assert not guard.refresh_limits().ready
    assert motor.writes == []


def test_autoload_waits_for_stationary_axis(tmp_path):
    guard, motor, _ = make_guard(tmp_path, auto_load=True)
    motor.registers['V'] = '100'
    assert not guard.refresh_limits().ready
    assert motor.writes == []
    motor.registers['V'] = '0'
    assert guard.refresh_limits().ready


@pytest.mark.parametrize('pressed', ['upper', 'lower'])
def test_pressed_switch_cannot_be_bypassed_by_startup_defaults(tmp_path, pressed):
    guard, motor, _ = make_guard(tmp_path, auto_load=True)
    motor.press(pressed)
    status = guard.refresh_limits()
    assert status.upper if pressed == 'upper' else status.lower
    assert not guard.status.ready
    assert not any(command.startswith(('IS=', 'MA', 'ER=')) for command in motor.writes)


def test_automatic_setup_does_not_clear_existing_controller_fault(tmp_path):
    guard, motor, _ = make_guard(tmp_path, auto_load=True)
    motor.registers.update(EF='1', ER='22')
    status = guard.refresh_limits()
    assert status.latched and status.fault_code == 22 and not status.ready
    assert motor.writes == []


def test_config_drift_after_auto_load_stops_instead_of_silently_reloading(tmp_path):
    guard, motor, _ = make_guard(tmp_path, auto_load=True)
    assert guard.refresh_limits().ready
    motor.calls.clear()
    motor.registers['LM'] = '4'
    assert guard.refresh_limits().latched
    assert motor.writes == ['SL 0']
    assert not guard.status.ready


def test_existing_profile_first_seen_in_motion_cannot_autorewrite_later_drift(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True, auto_load=True)
    motor.registers['V'] = '100'
    assert guard.refresh_limits().ready
    motor.registers.update(V='0', LM='4')
    assert guard.refresh_limits().latched
    assert motor.writes == ['SL 0']


def test_failed_autoload_readback_does_not_repeat_writes_or_unlock(tmp_path):
    guard, motor, _ = make_guard(tmp_path, auto_load=True)
    original = motor.transact

    def ignore_assignments(commands, query):
        result = original(commands, query)
        if any(command.startswith('IS=') for command in commands):
            motor.inputs[2] = (2, 0, 1)
        return result

    motor.transact = ignore_assignments
    with pytest.raises(TranslationSafetyError, match='readback'):
        guard.refresh_limits()
    writes = list(motor.writes)
    assert not guard.refresh_limits().ready
    assert guard.status.latched and motor.writes == writes


def test_failed_accepted_profile_save_keeps_motion_locked(tmp_path, monkeypatch):
    from cz_control.devices.translation import limit_safety
    guard, motor, _ = make_guard(tmp_path, auto_load=True)
    monkeypatch.setattr(limit_safety, 'save_profile', lambda *_: (_ for _ in ()).throw(OSError('disk full')))
    with pytest.raises(OSError):
        guard.refresh_limits()
    assert not guard.refresh_limits().ready and guard.status.latched
    assert motor.saved == 0


def test_manual_restore_repairs_corrupt_profile_without_mandatory_tests(tmp_path):
    guard, motor, clock = make_guard(tmp_path)
    guard.path.write_text('{"schema": 1}')
    repair = GuardedTranslationAxis(guard.axis, path=guard.path, writes_enabled=True, monotonic=clock)
    assert not repair.refresh_limits().ready
    assert repair.restore_agreed_setup(expected_identity=('LMDCE423', motor.registers['SN'], motor.registers['VR'])).ready
    assert load_profile(guard.path).basis == 'operator_accepted'
    assert motor.saved == 0


def test_restore_confirmation_cannot_change_target_motor_identity(tmp_path):
    guard, motor, _ = make_guard(tmp_path)
    with pytest.raises(TranslationSafetyError, match='identity changed'):
        guard.restore_agreed_setup(expected_identity=('LMDCE423', 'old-serial', motor.registers['VR']))
    assert motor.writes == []


def test_automatic_acceptance_does_not_mark_unperformed_tests_as_passed(tmp_path):
    config = LimitConfiguration('LMDCE423', '123', 'LMDCM 5.017, Hw: 2.8', EXPECTED_INPUTS, 1, 0, 256, 0)
    with pytest.raises(ValueError):
        LimitProfile(2, config, '', ('upper', 'lower'), ('upper', 'lower'), {},
                     basis='operator_accepted', adopted_at='now')


@pytest.mark.parametrize('side, away, blocked', [('lower', 1, -1), ('upper', -1, 1)])
def test_active_limit_allows_fresh_normal_move_away_but_never_toward(tmp_path, side, away, blocked):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    guard.refresh_limits()
    motor.press(side, stop=True)
    status = guard.refresh_limits()
    assert status.ready and status.allows(away) and not status.allows(blocked)
    assert not status.latched
    writes = len(motor.writes)
    with pytest.raises(TranslationSafetyError, match='blocks'):
        guard.move_to_mm(blocked, 10, profile=MotionProfile.SETUP)
    assert len(motor.writes) == writes
    guard.move_to_mm(away, 10, profile=MotionProfile.SETUP)
    assert motor.writes[-1] == f'MA {-away * 512000}'
    assert 'ER=0' in motor.writes
    before = len(motor.writes)
    guard.refresh_limits()
    assert 'SL 0' not in motor.writes[before:]


@pytest.mark.parametrize('method', ['start_velocity', 'move_relative_mm'])
def test_directional_guard_covers_velocity_and_relative_commands(tmp_path, method):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    motor.press('lower', stop=True)
    action = getattr(guard, method)
    args = (-1,) if method == 'start_velocity' else (-1, 10)
    with pytest.raises(TranslationSafetyError):
        action(*args, profile=MotionProfile.SETUP)
    args = (1,) if method == 'start_velocity' else (1, 10)
    action(*args, profile=MotionProfile.SETUP)
    assert not guard.status.latched


def test_release_during_deceleration_waits_for_standstill_before_clearing(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    motor.press('lower', stop=True)
    guard.refresh_limits()
    motor.release('lower')
    motor.registers['V'] = '100'
    guard.refresh_limits()
    assert 'ER=0' not in motor.writes
    motor.registers['V'] = '0'
    assert guard.refresh_limits().ready
    assert motor.writes.count('ER=0') == 1
    for _ in range(3):
        guard.refresh_limits()
    assert motor.writes.count('ER=0') == 1
    assert not any(command.startswith(('MA', 'MR')) for command in motor.writes)


def test_unrelated_fault_arriving_during_limit_clear_is_never_acknowledged(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    motor.press('lower', stop=True)
    guard.refresh_limits()
    motor.release('lower')
    original = motor.transact
    reads = 0

    def new_fault(commands, query):
        nonlocal reads
        if query == 'PR ER':
            reads += 1
            if reads == 2:
                motor.registers.update(EF='1', ER='22')
        return original(commands, query)

    motor.transact = new_fault
    with pytest.raises(TranslationControllerError):
        guard.refresh_limits()
    assert guard.status.latched and guard.status.fault_code == 22
    assert 'ER=0' not in motor.writes


def test_between_poll_limit_pulse_cancels_step_once_then_polling_continues(tmp_path):
    guard, motor, clock = make_guard(tmp_path, saved=True)
    runtime = TranslationRuntime(guard, D(-300), D(20), monotonic=clock)
    permit = StepPermit(clock())
    runtime.start_step(runtime.prepare_step_plan(D(-25), D(10)), permit)
    motor.registers.update(P='5120000', V='0', EF='1', ER='83')
    # Switch is already released by the next poll; controller ER still records it.
    with pytest.raises(TranslationSafetyError, match='Limit switch reached'):
        poll_translation(runtime)
    assert permit.cancelled.is_set() and not runtime.active
    for _ in range(4):
        snapshot = poll_translation(runtime)
        assert snapshot.error_code == 0 and snapshot.limit_status.ready
    assert sum(command.startswith('MA') for command in motor.writes) == 1


def test_step_can_start_away_from_an_already_pressed_upper_switch(tmp_path):
    guard, motor, clock = make_guard(tmp_path, saved=True)
    motor.press('upper', stop=True)
    runtime = TranslationRuntime(guard, D(-300), D(20), monotonic=clock)
    plan = runtime.prepare_step_plan(D(-10), D(10))
    runtime.start_step(plan, StepPermit(clock()))
    assert motor.writes[-1] == 'MA 5120000'


def test_unknown_controller_error_flag_is_not_treated_as_a_released_limit(tmp_path):
    guard, motor, _ = make_guard(tmp_path, saved=True)
    motor.registers.update(EF='1', ER='0')
    status = guard.refresh_limits()
    assert status.latched and not status.ready
    assert motor.writes == []


@pytest.mark.parametrize("query", ["PR P", "PR V"], ids=["position", "velocity"])
def test_failed_feedback_during_continuous_jog(tmp_path, query):
    guard, motor, clock = make_guard(tmp_path, saved=True)
    axis = TranslationRuntime(guard, D(-300), D(20), monotonic=clock)
    axis.verify_configuration()
    axis.start_velocity(D(120), profile=MotionProfile.SETUP)
    motor.calls.clear()
    transact = motor.transact

    def fail_one_read(commands, register):
        if not commands and register == query:
            raise TimeoutError("simulated lost feedback")
        return transact(commands, register)

    motor.transact = fail_one_read
    with pytest.raises(TimeoutError, match="simulated lost feedback"):
        poll_translation(axis)
    assert "SL 0" in motor.writes and guard.status.latched


def test_a_second_lost_read_cannot_hide_unconfirmed_stop(tmp_path):
    guard, motor, clock = make_guard(tmp_path, saved=True)
    axis = TranslationRuntime(guard, D(-300), D(20), monotonic=clock)
    axis.verify_configuration()
    axis.start_velocity(D(120), profile=MotionProfile.SETUP)
    motor.failed = True
    for _ in range(2):
        with pytest.raises(TimeoutError):
            poll_translation(axis)
        assert guard.status.latched and not guard.status.ready
        assert "STOP NOT CONFIRMED" in guard.status.reason
