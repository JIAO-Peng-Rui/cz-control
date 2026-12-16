"""Session-owned UDC power feedback, using the existing generator worker only.

Power here is the legacy U%*I%/100 indicator; PDC remains a separate readback.

Automatic recovery (approved by the persons in charge, 2026-12-15): when fault
519/50 (shown as 51950) is the only pending fault and this session had output
on, the worker resets it, re-enables output at zero and then writes the
previous UDC voltage request back in one step, with the previous working power,
target and slope. The rule and its bookkeeping are in fault_recovery.py; the
device commands are in _auto_recover here.
Every other fault, lost feedback or unexpected stop still latches for review,
and a recovered link alone never enables output.
"""
from collections import deque
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR
from statistics import median

from cz_control.devices.generator import OperatingState, RegulationMode
from .fault_recovery import ControlState, FaultRecovery, Step
from .generator_controls import generator_interlock_message
from .runtime import DeviceEvent, GeneratorReviewRequired, GeneratorRuntime, GeneratorSnapshot

D = Decimal

# (function number, fault number) pairs eligible for automatic reset and restart.
AUTO_RECOVERY_FAULTS = frozenset({(519, 50)})
# A stop observed shortly before the fault code belongs to the same event.
RECOVERY_LINK_SECONDS = 10
MANUAL_REVIEW = "manual review and zero-setpoint enable required"


class LoadMonitor:
    """Frozen per-output-session reference; sustained deviations, no power action."""
    def __init__(self, threshold=30):
        self.threshold = D(str(threshold))
        if not self.threshold.is_finite() or not 5 <= self.threshold <= 200:
            raise ValueError("Load warning threshold must be 5–200%")
        self.reset()

    def reset(self):
        self.reference = None
        self.samples = deque(maxlen=32)
        self.since = None
        self.warning = ""
        self.change = None
        self.ratio = None

    def update(self, now, voltage, current, *, on, settled):
        if not on:
            self.reset()
            return
        self.ratio = None if voltage < 1 else current/voltage
        if self.ratio is None:
            self.samples.clear(); self.since = None
            self.change = None
            return
        if self.reference is None:
            if not settled or current < D("0.1"):
                self.samples.clear()
                return
            if self.samples and now-self.samples[-1][0] < 1:
                return
            self.samples.append((now, self.ratio, voltage, current))
            if len(self.samples) >= 5 and now-self.samples[0][0] >= 5:
                values = [x[1] for x in self.samples]
                centre = median(values)
                stable = all((max(row[n] for row in self.samples)-min(row[n] for row in self.samples))/median(row[n] for row in self.samples) <= D("0.05") for n in (2,3))
                if centre > 0 and stable and (max(values)-min(values))/centre <= D("0.05"):
                    self.reference = centre
                else:
                    self.samples.popleft()
            return
        self.change = (self.ratio/self.reference-1)*100
        if abs(self.change) > self.threshold:
            if self.since is None: self.since = now
            if now-self.since >= 3:
                self.warning = (f"Load changed {self.change:+.1f}% from reference (I/U). "
                                "Check voltage, current and furnace conditions. Advisory only.")
        elif abs(self.change) < self.threshold/2:
            self.since = None
            self.warning = ""
        else:
            self.since = None


class UdcGeneratorRuntime(GeneratorRuntime):
    """Legacy-style nested feedback with explicit limits and feedback-loss trips."""
    def __init__(self, generator, *, maximum_power=5, maximum_voltage=5,
                 load_warning_percent=30, recording_health=None,
                 auto_recovery_faults=None, recovery_retry_seconds=2, recovery_attempts=15, **kwargs):
        super().__init__(generator, **kwargs)
        self.maximum_power = D(str(maximum_power))
        self.maximum_voltage = D(str(maximum_voltage))
        if not all(v.is_finite() and 0 < v <= 100 for v in (self.maximum_power,self.maximum_voltage)):
            raise ValueError("Power and UDC ceilings must be greater than zero and at most 100")
        self.load = LoadMonitor(load_warning_percent)
        self.recording_health = recording_health
        self._active = False
        self._target = D(0)
        self._working = D(0)
        self._slope = D(1)
        self._last_time = None
        self._last_snapshot = None
        self._last_received = None
        self._ramping = False
        self._cooling_active = self._cooling_review = False
        self.cooling_trip_id = 0
        self._reset_attempted_trip = None
        self._reset_review_id = 0
        self._reset_review_open = False
        self.recovery = FaultRecovery(
            AUTO_RECOVERY_FAULTS if auto_recovery_faults is None else auto_recovery_faults,
            attempts=recovery_attempts, retry_seconds=recovery_retry_seconds,
            link_seconds=RECOVERY_LINK_SECONDS)
        self._recovering = False    # True only while _auto_recover runs its own enable

    def poll(self):
        try:
            return super().poll()
        except Exception:
            self._reset_review_open = False
            raise

    def reset_reviewed_cooling_fault(self, trip_id, review_id, *, check_confirmation):
        """One operator confirmation covers one write for the observed episode."""
        def verify_review():
            check_confirmation()
            if (not self._manage_output or not self._cooling_active or not self._cooling_review
                    or not self.output_interlock or self.cooling_trip_id != trip_id
                    or not self._reset_review_open or self._reset_review_id != review_id):
                raise GeneratorReviewRequired("Cooling fault or control session changed. Review the current fault.")
            if self._reset_attempted_trip == trip_id:
                raise GeneratorReviewRequired("Reset already attempted for this trip. Check the generator panel.")

        def consume_review():
            verify_review()
            self._reset_attempted_trip = trip_id

        verify_review()
        try:
            self.generator.reset_cooling_fault(before_write=consume_review)
            sample = self._poll_checked(advance=False)
        except Exception as error:
            if self._reset_attempted_trip == trip_id:
                raise RuntimeError(f"Reset outcome unconfirmed. Check the generator panel. {error}") from error
            raise
        if self.on_command_sample is not None:
            self.on_command_sample(sample)
        if sample.operating_state is not OperatingState.OFF or sample.switching_on or sample.setpoint_percent != 0:
            self.disable_output()
            raise GeneratorReviewRequired("Unexpected output state after reset. Output OFF requested. Check the panel.")
        if sample.fault_count or sample.fault_number:
            raise GeneratorReviewRequired(
                f"Reset acknowledged. Generator still reports {sample.fault_count} fault(s), "
                f"code {sample.fault_function}/{sample.fault_number:02d}. Check the panel.")
        return "Fault clearance confirmed. Generator OFF at zero."

    def reset_fault(self, *, check_confirmation=lambda: None):
        """Operator-requested reset: the software stand-in for the panel's reset key.

        Under RS232 remote control the panel cannot reset, so a fault that
        automatic recovery gave up on, or any other fault, could not be cleared
        at all. Each request sends one reset and may be repeated. Output must
        already be OFF; the zero request is confirmed first, and output is
        never switched on here. Enable output stays a separate operator action.
        """
        if not self._manage_output:
            raise ValueError("Generator controls are locked")
        faults = self.generator.read_fault_summary()
        if not (faults.count or faults.fault_number):
            return "No generator fault is pending. Nothing was sent."
        if (self.generator.read_operating_state() is not OperatingState.OFF
                or self.generator.read_status().switching_on):
            raise ValueError("Output is ON. Use Output OFF, then reset the fault.")
        label = f"{faults.function_number}/{faults.fault_number:02d}"
        self.disable_output()   # confirms block/OFF and a zero request; ends automatic recovery
        try:
            self.generator.reset_fault(before_write=check_confirmation)
            sample = self._poll_checked(advance=False)
        except GeneratorReviewRequired:
            raise
        except Exception as error:
            raise RuntimeError(f"Reset of fault {label} not confirmed. {error}") from error
        if self.on_command_sample is not None:
            self.on_command_sample(sample)
        if sample.fault_count or sample.fault_number:
            raise ValueError(
                f"Reset sent. The generator still reports {sample.fault_count} fault(s), "
                f"code {sample.fault_function}/{sample.fault_number:02d}. Resolve the cause, then reset again.")
        return f"Fault {label} cleared. Generator OFF at zero. Use Enable output to continue."

    def enable_output(self):
        # A duplicate click is a rejected request, not a failed ON transition.
        # Only enter the enable/trip sequence after confirming the precondition.
        if not self._manage_output:
            raise ValueError("Generator controls are locked")
        if self._active or self._was_output_on or self.generator.read_operating_state() is not OperatingState.OFF:
            raise ValueError("Output already enabled or awaiting feedback. Use the existing controls.")
        if self.generator.read_power_setpoint_percent().raw != 0:
            raise ValueError("Enable requires a zero setpoint")
        if not self._recovering:
            self.recovery.cancel("explicit Enable output")
        if self._cooling_review:
            faults = self.generator.read_fault_summary()
            if faults.count or faults.fault_number:
                self._check_faults(faults)
                raise ValueError("Cooling review required. Resolve all generator faults before enabling.")
        self._active = self._ramping = False
        self._last_time = None
        self._target = self._working = D(0)
        self.load.reset()
        try:
            # This path is only reached from explicit, confirmed Enable output.
            if self.generator.read_regulation_mode() is not RegulationMode.UDC:
                self.generator.set_regulation_mode(RegulationMode.UDC)
            self.generator.enable_output(required_mode=RegulationMode.UDC)
        except Exception as error:
            self._trip(f"UDC output enable not confirmed: {error}")
            raise
        self.output_interlock = ""
        self._last_snapshot = self._last_received = None
        self._cooling_active = self._cooling_review = False
        self._was_output_on = True
        self._trip_stop_attempted = False

    def disable_output(self):
        if not self._manage_output:
            raise ValueError("Generator controls are locked")
        self.recovery.cancel("Output OFF")
        self._active = self._ramping = False
        self._was_output_on = False
        self._last_snapshot = self._last_received = None
        self._target = self._working = D(0)
        self._last_time = None
        self.load.reset()
        try:
            self.generator.disable_output()
            if self.generator.read_regulation_mode() is RegulationMode.PDC:
                self.generator.set_power_setpoint_percent(0)
            else:
                self.generator.set_voltage_setpoint_percent(0)
        except Exception as error:
            self.output_interlock = f"UDC OFF / zero voltage not confirmed: {error}"
            raise

    def _trip(self, reason):
        if self._active or self._was_output_on:
            # Saved before anything is cancelled; used only by automatic recovery.
            self.recovery.remember(self._control_state(), self._monotonic(), reason)
        self._active = self._ramping = False
        super()._trip(reason)

    # ---- automatic recovery from fault 51950 (rule: fault_recovery.py) ----
    def _control_state(self):
        """The session's request, with the voltage request from the last good poll."""
        snap, request = self._last_snapshot, None
        if (snap is not None and self._last_received is not None
                and 0 <= self._monotonic() - self._last_received <= 3
                and snap.selected_mode is RegulationMode.UDC
                and snap.operating_state is OperatingState.ON and snap.switching_on):
            request = snap.setpoint_percent
        return ControlState(self._active, self._working, self._target, self._slope, request)

    def _voltage_ceiling(self):
        # Quantized voltage ceiling is independent of requested power ceiling.
        scale = self.generator.scale
        return scale.raw_to_percent(int(
            (self.maximum_voltage*scale.maximum_raw/100).to_integral_value(rounding=ROUND_FLOOR)))

    def _auto_recover(self, faults):
        """Carry out what the recovery rule says is due. Returns True after device I/O.

        Runs in the generator worker after _check_faults has recorded the trip
        and attempted block/OFF. A restart attempt confirms OFF and a zero UDC
        request, sends one guarded reset (the driver re-checks RS232, OFF, zero
        setpoint and that 51950 is the only pending fault), confirms the fault
        is gone, uses the normal guarded zero-setpoint enable and then restores
        the previous request.
        """
        if not self._manage_output:
            return False
        recovery, now = self.recovery, self._monotonic()
        step = recovery.next_step(faults, now)
        if step is Step.NONE:
            return False
        if step is Step.HAND_OVER:
            self.output_interlock = f"Generator fault {recovery.label}; {MANUAL_REVIEW}"
            return False
        if step is Step.RESET:
            try:
                self.generator.reset_cooling_fault(before_write=lambda: None)
                recovery.idle_reset(cleared=self._fault_cleared())
            except Exception:
                pass  # the fault stays visible and is handled as before
            return True
        self.output_interlock = recovery.progress()
        if step is Step.WAIT:
            return False
        self._recovering = True
        try:
            self.generator.disable_output()
            self.generator.set_voltage_setpoint_percent(0)
            if faults.count or faults.fault_number:
                self.generator.reset_cooling_fault(before_write=lambda: None)
                after = self.generator.read_fault_summary()
                if after.count or after.fault_number:
                    raise ValueError(f"fault {after.function_number}/{after.fault_number:02d} still reported after reset")
            self.enable_output()
        except Exception as error:
            if recovery.failed(error):
                try:
                    cleared = self._fault_cleared()
                except Exception:
                    cleared = False
                self.output_interlock = f"{recovery.stop(now, cleared=cleared)}; {MANUAL_REVIEW}"
            else:
                self.output_interlock = recovery.progress()
            return True
        finally:
            self._recovering = False
        recovery.restarted(now, self._restore(recovery.saved))
        return True

    def _fault_cleared(self):
        after = self.generator.read_fault_summary()
        return not (after.count or after.fault_number)

    def _restore(self, state):
        """Put the session's request back as it was just before the trip.

        Output is ON at a zero request at this point. The working power, target
        and slope return unchanged, and the last voltage request is written back
        in one step (within the configured voltage ceiling) so heating resumes
        at once instead of climbing at the feedback loop's 1 point per second.
        """
        if not state.active:
            return "No ramp was active."
        self._working, self._target, self._slope = state.working, state.target, state.slope
        self._ramping = self._working != self._target
        self._active = True
        self._last_time = None
        text = f"Working power {state.working:.3f}% and target {state.target:.3f}% restored"
        if not state.request:
            return text + "; no earlier voltage request was available, so feedback raises it."
        request = min(state.request, self._voltage_ceiling())
        try:
            self.generator.set_voltage_setpoint_percent(request)
        except Exception as error:
            return text + f"; voltage request not written back ({error}), so feedback raises it."
        return text + f"; UDC voltage request written back to {request:.3f}% in one step."

    def _check_faults(self, faults):
        """React before a subsequent feedback read can time out or hide a trip."""
        cooling = (faults.function_number, faults.fault_number) == (519, 50)
        first = cooling and not self._cooling_active
        if first:
            self.cooling_trip_id += 1
        self._cooling_active = cooling
        if not (faults.count or faults.fault_number):
            return
        reason = f"Generator fault {faults.function_number}/{faults.fault_number:02d}"
        if not faults.count:
            reason = f"Conflicting generator readings (fault count 0, code {faults.function_number}{faults.fault_number:02d})"
        if cooling:
            self._cooling_review = True
            reason += " (power supply cooling flow)"
        if not first or self.on_cooling_trip is None:
            self._trip(reason)
            return
        now = self._monotonic()
        previous = self._last_snapshot
        # Stop first, even if a malformed timestamp prevents a later comparison.
        eligible = not self.output_interlock
        active, ramping = self._active, self._ramping
        target, working, slope = self._target, self._working, self._slope
        self._trip(reason)
        age = None if self._last_received is None else now - self._last_received
        usable = (eligible and previous is not None and age is not None and 0 <= age <= 3
                  and previous.selected_mode is RegulationMode.UDC
                  and previous.operating_state is OperatingState.ON and previous.switching_on
                  and previous.ready and not previous.fault_count and not previous.fault_number
                  and all(stamp is not None and 0 <= (faults.received_at - stamp).total_seconds() <= 3
                          for stamp in (previous.nominal_acquired_at, previous.voltage_acquired_at,
                                        previous.current_acquired_at, previous.pdc_acquired_at))
                  and not previous.output_interlock)
        controlled = usable and active
        data = {
            "fault": faults, "previous_age_s": age, "previous": previous if usable else None,
            "target_percent": target if controlled else None,
            "working_percent": working if controlled else None,
            "slope_percent_per_hour": slope if controlled else None,
            "ramping": ramping if controlled else None, "interlock": self.output_interlock,
        }
        self.on_cooling_trip(DeviceEvent("generator", "cooling_trip", data, faults.received_at, now))

    def start_ramp(self, target_percent, slope_percent_per_hour):
        target, slope = D(str(target_percent)), D(str(slope_percent_per_hour))
        if not target.is_finite() or not 0 <= target <= self.maximum_power:
            raise ValueError(f"Requested power indicator must be 0–{self.maximum_power}%")
        if not slope.is_finite() or slope <= 0:
            raise ValueError("Ramp slope must be positive")
        if not self._manage_output:
            raise ValueError("Generator controls are locked")
        # Validate a fresh acquisition without advancing the previous request.
        # Publish this acquisition once even if the request is subsequently rejected.
        try:
            snapshot = self._poll_checked(advance=False)
            if self.on_command_sample is not None:
                self.on_command_sample(snapshot)
        except Exception as error:
            self._trip(f"Generator feedback / ramp failed: {error}")
            raise
        if (target == 0 and snapshot.operating_state is OperatingState.OFF
                and snapshot.selected_mode is RegulationMode.UDC):
            self.generator.set_voltage_setpoint_percent(0)
            self._working = self._target = D(0)
            self._active = self._ramping = False
            return target
        if self.output_interlock:
            # The latched reason describes the first trip, which may have
            # cleared or been followed by a different fault since then.
            reason = generator_interlock_message(snapshot)
            if snapshot.cooling_review_pending:
                raise GeneratorReviewRequired(reason)
            raise ValueError(reason)
        if snapshot.selected_mode is not RegulationMode.UDC:
            raise ValueError("Select UDC using explicit Enable output before a power ramp")
        if snapshot.operating_state is not OperatingState.ON or not snapshot.switching_on:
            raise ValueError("Enable output at zero before starting the UDC power ramp")
        if not snapshot.ready or snapshot.remote_label not in {"RS232", "RS485"}:
            raise ValueError("A ready generator in serial remote control is required")
        if self.recording_health and self.recording_health():
            raise ValueError("Resolve the recording fault before starting a ramp")
        if not self._active:
            self._working = snapshot.calculated_power_percent
        self._target, self._slope = target, slope
        self._active = True
        self._ramping = self._working != target
        self._was_output_on = True
        return target

    def cancel_ramp(self):
        # Hold freezes requested power, while voltage feedback continues.
        self._target = self._working
        self._ramping = False
        self._ramp = None

    def reset_load_reference(self):
        snap = self._last_snapshot
        if (snap is None or self._last_received is None or
                self._monotonic()-self._last_received > 3 or self._ramping or
                snap.operating_state is not OperatingState.ON or self.output_interlock or
                snap.voltage_percent < 1 or snap.current_percent < D("0.1")):
            raise ValueError("A fresh, steady output above the low-signal range is required")
        self.load.reset()
        return "Load reference cleared; a new reference needs at least five seconds of stable output"

    def _poll_checked(self, *, advance=True):
        started = self._monotonic()
        previous = self._last_time if self._active else None
        deadline = (min(previous, started) if previous is not None else started) + 3
        faults = self.generator.read_fault_summary()
        self._check_faults(faults)
        if self._auto_recover(faults):
            # Reset/restart commands were sent: use a fresh reading and time base.
            faults = self.generator.read_fault_summary()
            self._check_faults(faults)
            started = self._monotonic()
            previous = self._last_time if self._active else None
            deadline = (min(previous, started) if previous is not None else started) + 3
        mode = self.generator.read_regulation_mode()
        operating = self.generator.read_operating_state()
        status = self.generator.read_status()
        nominal = self.generator.read_power_setpoint_percent()  # UDC when selected
        pdc = self.generator.read_actual_power_percent()
        voltage = self.generator.read_actual_voltage_percent()
        current = self.generator.read_actual_current_percent()
        now = self._monotonic()
        # E7/E8 once per worker acquisition; reject invalid or old pairs before use.
        for reading in (voltage,current,pdc,nominal):
            if not reading.percent.is_finite() or not 0 <= reading.percent <= 100:
                raise ValueError("Invalid generator feedback")
            if not 0 <= (datetime.now(timezone.utc)-reading.received_at).total_seconds() <= 3:
                raise ValueError("Stale generator feedback")
        if abs((voltage.received_at-current.received_at).total_seconds()) > 2:
            raise ValueError("Voltage/current feedback acquisition gap is too large")
        measured = voltage.percent*current.percent/100
        on = operating is OperatingState.ON and status.switching_on
        if self._was_output_on and not on:
            self._trip("Generator power output stopped unexpectedly")
        elif (self._active or self._was_output_on) and (mode is not RegulationMode.UDC or
                status.remote_control_mode is None or status.remote_control_mode.name not in {"RS232","RS485"}):
            self._trip("Generator regulation / remote-control mode changed")
        elif self._active and not status.circuit_ready:
            self._trip("Generator no longer reports circuit ready")
        elif self._active and self.recording_health and self.recording_health():
            self._trip("Recording fault during UDC power control")
        elif self._active and (measured > self.maximum_power or pdc.percent > self.maximum_power):
            self._trip("Measured power exceeds the configured power ceiling")
        if now > deadline:
            if self._active or self._was_output_on:
                self._trip("UDC feedback cycle interrupted")
            elif not advance:
                raise ValueError("Generator feedback took too long to start a ramp")
        note = ""
        if advance and self._active and on and not self.output_interlock:
            dt = D(str(max(0, now-(self._last_time if self._last_time is not None else now))))
            # Same coarse/fine approach as legacy, elapsed-time based for scheduler drift.
            if self._ramping:
                gap = abs(self._target-self._working)
                if gap <= D("0.01"):
                    self._working = self._target
                else:
                    rate = self._slope/3600
                    if gap <= self._slope/1800: rate /= 10
                    step = min(gap,rate*dt)
                    self._working += step if self._target > self._working else -step
                self._ramping = self._working != self._target
            error = self._working-measured
            request = nominal.percent
            if self._working == 0 and not self._ramping:
                request = D(0)
            elif abs(error) > D("0.01"):
                step = max(-dt,min(dt,D(3)*error*dt))
                request += step
            ceiling = self._voltage_ceiling()
            request = max(D(0),min(ceiling,request))
            if request == ceiling and error > D("0.01"):
                note = "UDC voltage ceiling reached; requested power may not be attainable"
            if self.generator.scale.percent_to_raw(request) != nominal.raw:
                def check_write():
                    # Called inside the driver after any serial setup and mode reads.
                    if self.recording_health and self.recording_health():
                        raise ValueError("Recording fault before UDC write")
                    if self._monotonic() > deadline:
                        raise ValueError("UDC feedback cycle interrupted before voltage write")
                nominal = self.generator.set_voltage_setpoint_percent(request, before_write=check_write)
        self._last_time = now
        self.load.update(now,voltage.percent,current.percent,on=on and not self.output_interlock,
                         settled=not self._ramping)
        if self.output_interlock:
            operating = self.generator.read_operating_state()
            status = self.generator.read_status()
        reset_eligible = ((faults.count, faults.function_number, faults.fault_number) == (1, 519, 50)
                          and operating is OperatingState.OFF and not status.switching_on and nominal.raw == 0
                          and status.remote_control_mode is not None and status.remote_control_mode.name == "RS232")
        if reset_eligible and (not self._reset_review_open or self._last_received is None
                               or now - self._last_received > 3):
            self._reset_review_id += 1
        self._reset_review_open = reset_eligible
        # Observing an already-running generator never claims its output.
        # Only a confirmed Enable or an accepted ramp sets _was_output_on.
        snapshot = GeneratorSnapshot(mode,operating,nominal.percent,pdc.percent,
            status.remote_control_mode.name if status.remote_control_mode else "UNKNOWN",
            status.circuit_ready,status.switching_on,status.contactor_on,
            faults.count,faults.fault_number,self._ramping,self._target if self._active else None,
            fault_function=faults.function_number,output_interlock=self.output_interlock,
            working_power_percent=self._working if self._active else measured,
            calculated_power_percent=measured,voltage_percent=voltage.percent,current_percent=current.percent,
            load_ratio=self.load.ratio,load_reference=self.load.reference,
            load_change_percent=self.load.change,load_warning=self.load.warning,control_note=note,
            voltage_acquired_at=voltage.received_at,current_acquired_at=current.received_at,
            pdc_acquired_at=pdc.received_at,nominal_acquired_at=nominal.received_at,
            power_basis="U_percent*I_percent/100", cooling_review_required=self._cooling_review,
            cooling_trip_id=self.cooling_trip_id, cooling_reset_review_id=self._reset_review_id,
            recovery_count=self.recovery.count, recovery_note=self.recovery.note)
        self._last_snapshot,self._last_received = snapshot,now
        return snapshot
