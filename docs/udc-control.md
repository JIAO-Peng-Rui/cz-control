# Apple design: UDC power control

Updated 9 December 2026. Only the CZ apple design desktop edition is changed.
Physical **crystal-growth regulation remains disabled**. This update implements
manual heating/ramping and its voltage-feedback layer, not a mass-based PID.
UDC is chosen for comparative evaluation, not established here as universally
more stable than PDC. No generator was operated during development.

## Operator controls

Enter a target percentage and positive slope in percentage points/hour.
The readouts are **Working power**, **Actual power**, **Target**, in that order.
All three use the legacy indicator basis:

    calculated power = measured U% × measured I% / 100

Working power is the ramped request, not an average of measured power. This is
also how the recovered legacy controller uses its Current_Heating_power field.
Actual power means the result from the latest available voltage/current
readings; it is not an average or a high-frequency waveform measurement. The
redundant percentage-preview line under the target entry has been removed from
the Manual setup and calibration cards.

This indicator is not necessarily percent rated kW. The generator's PDC readback
is retained separately, and voltage/current plus UDC request are displayed.
The working request is initialized from the current indicator before a new ramp
takes ownership. Monitoring alone does not start voltage feedback.
E7/E8 readbacks are decoded as 0..1000 per mille, independently of the configured
nominal-setpoint wire scale (normally 0..4095). Do not change the wire scale merely
because the GUI uses percent. Fractional percent input is supported.

Connection setup contains **Power / PDC ceiling**, **UDC voltage ceiling**, and
**Load-change warning**. Both ceilings default to 5%, independently. Such a low
voltage ceiling may prevent reaching a requested power. The app reports saturation
rather than silently increasing the ceiling. Review apparatus limits before use.
The PDC readback and calculated power are both checked against the power ceiling
while feedback is active. Their different scales can cause the PDC ceiling to be
reached first. No proportionality between the scales is assumed.

Enable output is explicit and confirmed. It selects UDC only if OFF, zero nominal
setpoint, unlocked mode changes and existing status guards permit it, verifies the
mode, and performs the existing guarded ON/switching-release sequence. RS232 control
and nominal-value source must already be configured at the generator. Calibration
never changes mode or enables output. It reuses the same generator worker.

## Ramp and feedback

Only an explicitly started ramp activates automatic voltage adjustment. Merely
connecting to a running generator monitors it without taking over its output.
The working power request moves toward the target at the chosen rate. The legacy
coarse/fine approach and 0.01-percentage-point target tolerance are retained, using
elapsed monotonic time instead of accumulated assumed one-second ticks. Near the
target (gap <= slope/1800), the approach rate is reduced tenfold. At 20 points/hour,
a nominal 0 to 10% ramp takes about 30 minutes if voltage/power limits allow it.

The voltage controller subtracts the calculated power from the working request.
Above a 0.01-percentage-point error deadband it applies a gain of 3, with voltage
movement limited to +/-1 percentage point/second, then applies the independent
quantized voltage ceiling. It uses actual confirmed nominal voltage as its state,
avoiding stored integral windup beyond that ceiling. Zero power explicitly finishes
at zero UDC request. These are legacy-style initial values for testing, not gains
validated on this TRUMPF/furnace. Quantization and 0.1%-resolution feedback limit
small-power precision. Hold stops the power ramp; voltage feedback continues at
that fixed power request. OFF cancels both loops.

The legacy two-point reset to PDC readback is deliberately omitted: it mixes the
PDC scale with the U*I indicator and can create an unexpected setpoint jump.

## Load-change advisory

The monitored quantity is normalized I/U, not ohms, efficiency or reflected power.
After output is steady, a reference is learned from at least five seconds of samples
with voltage, current and ratio spread <=5%. Samples are decimated to one per second
in a bounded 32-sample buffer. It is unavailable below U=1% to avoid near-zero division. A reference is not
learned below I=0.1%; after a reference exists, loss of current is treated as a
100% decrease, not hidden as an unavailable measurement. The reference stays fixed for that output session.

A default 30% relative departure lasting three seconds produces an amber advisory;
returning within half the threshold clears it. Threshold is configurable 5..200%.
Normal thermal changes/nonlinear load behaviour may also change I/U: it is a
commissioning aid, not proof of a fault. It is not a water-flow measurement and
cannot replace cooling interlocks. There is no automatic voltage/power action from
this warning. The generator card shows **LOAD WARNING** in amber with inline detail.
No popup, focus change, acknowledgement, Hold, pause, Stop or reset is triggered.
The inline percentage updates continuously; the session log records activation
and clearance only, so changing numbers do not flood it. A voltage saturation
advisory separately shows **AT LIMIT**. Real device faults remain separate.
A confirmed **Relearn normal load…** clears the reference only at fresh,
non-ramping output, then learns it again from stable readings. This action is recorded.
Normally the operator does not need to use this button: the first normal load
is learned automatically. Relearning explicitly accepts a new normal after an
expected change in operating conditions; it does not calibrate power, change
voltage feedback, alter the ramp, or move a growth reference. The confirmation
explains this distinction and is a software-warning action, not an equipment
command. Output OFF resets the reference. Changing workspaces does not reset or
relearn it.

## Integrity, limits and verification

A single session generator worker acquires E7/E8/PDC and nominal feedback and
publishes once to SessionBackend. The controller does not sample from panel code.
Snapshots retain each reading's UTC acquisition time, power basis, working/target
request, measured PDC, U/I, reference, relative load change and warning text.
New bounded trend channels record U, I, UDC request, PDC, load ratio and change.
The existing SQLite recorder operates independently of GUI event consumption.
Power accessors are shared by manual readouts, trend extraction and trial snapshots.
Trial snapshot power schema 2 records actual/working/target together with the basis,
raw generator nominal voltage and separate PDC. Missing UDC indicator/reference
data is unavailable, never replaced with voltage or PDC. Original raw snapshot
fields retain their historical wire meanings; existing journal events are unchanged.
Older recordings without identified channel meanings use generic recorded-channel
labels and a review note. Demo projections explicitly mark synthetic power and
publish matching working/actual/target and synthetic U/I; they are not a furnace
model and must not be used to tune growth PI gains.
Faults, invalid/stale or widely separated readings, unexpected output loss, mode
change, recording fault, or an active-loop gap >3 seconds stop feedback and latch
a review requirement. Existing output block/OFF is attempted on writable sessions.
Read-only sessions never send control writes. Link/fault recovery never restarts.
No automatic fault reset or cooling-interlock bypass is introduced.

## Power supply cooling flow (51950)

**Automatic recovery, approved 2026-12-15.** On an unlocked session that had output on, a single pending 51950 is now reset and output restarted automatically, returning to the previous working power and ramp. The trip is still recorded as described below. The statements in this section that a disappearing fault does not authorize a reset, enable or replay now apply to every other fault and to sessions that did not have output on. See "Automatic recovery from 51950" in the README for the sequence, retry behaviour and how to cancel or switch it off. The generator's own cooling interlock is unchanged: a restart only succeeds once the generator itself reports the fault cleared.

Open **Session → Recording Details… → Cooling trips · 51950** to see a timestamp list for the current or a saved run. Select a period or press **Refresh** to read the latest committed events. Each row represents one detected episode. The display shows the newest 200 entries in the selected period, with acquisition times in UTC and the last usable UDC sample. The recording retains all committed events. Actual power uses the UDC voltage/current indicator. Missing prior values appear as dashes. This history cannot issue commands or change the current target.

The generator worker checks the fault summary before the remaining feedback reads on every poll, including during Hold, across workspace changes and after output is interrupted. The normal polling interval is one second. This is supervisory monitoring. A fault that appears and disappears between polls may be missed.

The supplied TRUMPF TruHeat MF manual A 05-0128-00.BEN-001-08 identifies function 519, fault 50 as power supply cooling water (p. 108). Water 1 is flow in the power supply unit (p. 115). The RS232 fault summary is not a continuous Water 1 measurement. The reset command clears all pending faults (pp. 137, 144). A recovered reading from the suspect sensor cannot independently establish cooling.

On the first observation of each 51950 episode, the worker cancels feedback and attempts the normal block/OFF on a writable session. It emits one timestamped `cooling_trip` event to the session recorder even if a subsequent measurement fails. A recent healthy ON sample includes the UDC request, voltage, current, power and acquisition times. Locally controlled ramps also preserve working power, target, rate and ramp state. Unavailable or stale values are omitted from the recovery record. The original measurements remain in the recording.

The shared header flags the fault or required review. Previous settings in the session log are for comparison only. Recovered communications or disappearing fault codes do not authorize a reset, output enable or replay. Resolve the cause and verify cooling under the approved equipment procedure before an operator considers a new start at zero. Read-only sessions never write to the generator.

* **COOLING 51950** means the generator reports the power supply cooling fault. A zero fault count with a nonzero fault code shows **CHECK** and keeps the interlock in effect.
* **REVIEW 51950** means the latest valid reading reports no current fault, but an earlier trip still requires review. A rejected **Start ramp** in this state records a `command_blocked` event and preserves the fresh reading. The original trip remains in the session record.
* After resolving the cause and verifying cooling flow at the power-supply branch, check the panel for other faults. Use **Output OFF** if needed to block switching and zero the stored request. For a single 51950, select **Tools → Review cooling fault 51950…** and confirm the reset for this occurrence. The generator clears all pending faults. The serial fault reads and reset are separate transactions. A fault arriving between them could also be cleared. The worker checks fault clearance and OFF/zero feedback after the acknowledgement. If readback or acknowledgement fails, check the panel. Each trip permits one reset write. The panel reset procedure is also available (manual p. 113). After clearance, **Enable output…** at zero and **Start ramp** each require a separate request.

The core ramp, feedback, limits, warning persistence, read-only behaviour, serial
scales, fault recovery, recording and workspace-independent ownership are covered
by automated tests. Physical stability and actual thermal response remain untested.
The source-only pre-change archive is in local-data/backups/20261209-before-udc.zip.
All configuration and recordings for this edition remain inside its own folder.

## Verification result

See `local-data/udc-change-verification.json` for the latest full-suite result.
Byte-hash comparison confirms
that the original CZ Control src/tests/docs trees were not modified. The Finder
launcher reads this source copy, so there is no separate executable rebuild.
Native visual verification could not be completed: macOS Accessibility is denied
for the automation session and the direct Tk smoke launch failed to access desktop
services. The failure occurred in Tk/AppKit initialization before application
widgets were built. Automated tests did not connect to physical equipment.
