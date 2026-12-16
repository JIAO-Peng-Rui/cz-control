# Mass/Power Control Proposal

Status: **design draft for scientific and safety review**. This document does
not contain approved operational gains and must not yet be used to control the
generator.

9 December 2026: only the Apple edition's manual UDC heating/ramping layer is
implemented. Growth playback, mass fitting and saved reference calibration do
not implement the mass/mass-rate PI loops below. Physical Start regulation
remains disabled. The controller-profile JSON is a design example, not a loaded
or commissioned runtime configuration.

## 1. Design objective

The software shall grow a prescribed crystal geometry by comparing the
measured mass trajectory with the trajectory predicted from material density,
crystal radius and translation. Generator power is the manipulated variable.

The implementation shall be understandable from its equations and recorded
configuration. It shall not reproduce undocumented behaviour from the legacy
program.

Several controllers must not independently write generator power. There is one
power-command path, with a cascade of clearly defined corrections:

1. the geometry planner calculates nominal mass and mass-rate trajectories;
2. a slow outer mass controller trims the requested mass-growth rate;
3. an inner mass-rate controller calculates one bounded power-indicator target;
4. the session generator worker ramps the working power toward that target and
   adjusts the UDC voltage request to track it using measured U and I;
5. a supervisor applies safety limits and decides whether feedback control is
   permitted at all.

## 2. Required physical definition

The operator confirmed that the crystal/seed/pull-shaft assembly is weighed.
The balance is tared after attaching the seed, then the seed is introduced and
stabilized manually. At an explicitly confirmed growth Start, capture the
instantaneous fresh balance reading as `m_reference`. The usual contact reading
near 0.6 g is an observation for this seed/melt, not a software constant or an
extra correction to add after baseline capture. It must not be subtracted twice.

The raw balance signal is normalized into increasing crystal-equivalent mass:

```text
m_crystal_equivalent = signal_sign * (m_raw - m_reference) + corrections
```

`signal_sign` is an equipment property, not a setting that an operator changes
during a run. It is +1 for increasing crystal mass on this setup; verify the
installed balance sign before commissioning. The raw expected mass path is
`m_reference + M_geometry(t)` for a fresh attempt. Meniscus, buoyancy, evaporation and balance drift corrections
must be documented separately rather than hidden in PID gains.

## 3. Geometry model

The geometry is entered as ordered axial points `(z_mm, diameter_mm)` with
optional names such as neck, shoulder, body and tail. Radius is interpolated
linearly between points.

For a segment of length `L` whose end radii are `r0` and `r1`, the exact volume
of the linear taper is:

```text
V_segment = pi * L / 3 * (r0^2 + r0*r1 + r1^2)
```

The target accumulated mass is:

```text
M_geometry(z) = density * integral(pi * r(z)^2 dz)
M_target(z) = M_geometry(z)                         # net mass, fresh attempt
m_raw_target(z) = m_reference + M_target(z)        # raw balance path
```

The first nominal mass-rate model is:

```text
q_geometry = dM_target/dt = density * pi * r(z)^2 * v_growth
```

Initially, `v_growth` is taken from translation speed using an explicitly
reviewed sign convention. Melt-level motion and meniscus corrections can be
added only as named model terms after experimental validation.

At initialization the complete geometry is validated and converted into a
read-only run schedule containing position, target diameter, target mass,
nominal mass rate, growth section and approved gain schedule. No operator has
to edit controller values when moving from neck to shoulder or body.

## 4. Measurement estimator

Raw point-to-point mass differences are too noisy for feedback. Timestamped
balance samples are processed by a robust linear fit over a configurable time
window:

```text
M_hat = filtered crystal-equivalent mass
q_hat = slope of fitted mass versus time
```

The estimator reports data age, window length, residual noise and confidence.
Feedback is disabled if readings are stale, the fit is invalid, or noise is
outside the approved range.

The estimator is part of the saved controller profile. Changing its window
changes the effective control delay and therefore requires revalidation of the
gains.

Display settings are independent: plot lookback, zoom, point limit and drawing
decimation must never change acquisition cadence, estimator lookback, estimator
point count, gains or controller timing. The future control estimator must use
original valid acquisition samples and timestamps from the session publication
path, before GUI event coalescing or plot reduction. Its bounded buffer must
cover the complete approved window at the configured acquisition rate. The
number of valid points is an estimator result, not a graph setting. Save both
the intended window in seconds and the actual oldest/newest sample times and
valid count; do not silently shorten the window when data is missing. Plot fits
may use different windows/points and must remain labelled as view-only results.

9 December legacy-source check: the recovered `cristal_v4.vi` calls
`Win sub vi/calcul poids.vi`. Its saved source defaults are weight-analysis
depth 10, mass-rate analysis depth 30, and derivative-average depth 1. The
referenced subVI selects a recent weight subset for `Mean.vi`, performs a
first-order `General Polynomial Fit.vi` on the selected time/mass subsets and
averages the resulting slope over the configured derivative subset. The
10-point weight average is selected according to balance status. The three
main historical arrays have an 8000-element capacity; that is not the regression
sample count. Gateway V3 waits 1000 ms before each serial balance read and
broadcasts the result over UDP. Nominally a 30-point fit spans 29 one-second
intervals; serial/network delays make the true duration depend on timestamps.
The fuzzy power-correction interval is separate and variable. These are source
defaults and recovered firmware behaviour, not verified settings or firmware
from the currently running machine. They are reference evidence, not approved
estimator settings for this furnace. In the current Apple demo, changing plot
lookback or point reduction leaves session estimation and raw recordings
unchanged. Physical mass PI remains unimplemented and disabled.

Implemented measurement preparation, 9 December 2026: the shared
`GrowthSamplingSettings` defaults to a 0.5-second balance polling interval and a
30-second fitting window (about 60 readings, 61 with both exact endpoints).
`SessionBackend` owns a passive `RollingMassEstimator`. Each original balance
event supplies one timestamped mass before GUI coalescing. A centred ordinary
least-squares fit uses the time window, not a fixed point count or plot subset.
No additional preliminary moving average is enabled. These are initial test
settings; the window, residual limits and any added filtering still need
validation on this furnace before physical PI control.

The estimator stores at most 4096 samples, independently of plot history. It
reports actual sample count, time span, measured cadence, residual RMS and
acquisition provenance. A complete window must accumulate before status becomes
`available`; that status does not certify readiness for physical control.
Three requested sampling intervals is the initial gap/staleness threshold for
this passive diagnostic. A gap, invalid reading, backwards/duplicate timestamp,
capacity overrun, disconnection or tare cannot silently join unrelated data.
Recording faults and closed sessions are exposed in the estimate status. These
states do not send power or motion commands. Existing UDC safety handling is
unchanged.

Raw reading payloads remain unchanged. Derived fit trends share their source
event sequence in SQLite, and the estimator settings/status-code definitions
are saved in session metadata. New trial settings and reference snapshots also
retain the actual session sampling settings. UI/controller drafts do not mutate
active settings. The unfinished Controller settings area shows the planned
2 readings/s and 30-second window. The existing demo profile/view fitting uses
accelerated growth time; the passive estimator always uses actual acquisition
seconds, so its simulated slope is not a physical-furnace tuning result.

## 5. Proposed controller cascade

### 5.1 Outer accumulated-mass PI controller

The outer loop corrects slow accumulated geometry error:

```text
e_M = M_target - M_hat
q_request = q_geometry + clamp(Kp_M*e_M + Ki_M*integral(e_M), -dq_max, +dq_max)
```

This loop is deliberately slow. Its output is a small mass-rate trim, not a
power command. Derivative action is initially disabled because the inner loop
already uses mass-rate information.

### 5.2 Inner mass-rate PI controller

The inner loop corrects growth-rate error:

```text
e_q = q_request - q_hat
c_q = Kp_q*e_q + Ki_q*integral(e_q)
P_unlimited = P_feedforward - c_q
```

The minus sign represents the expected plant direction: when actual growth is
too slow, power must decrease. That direction must be confirmed experimentally
and stored as a locked equipment property.

Initial commissioning uses PI control (`Kd_q = 0`). Filtered derivative action
may be reviewed later, but it must act on measurement rather than setpoint to
avoid derivative kick.

Both integrators have anti-windup. They stop or back-calculate whenever power,
power-slope or controller-authority limits are active.

### 5.3 Feedforward power

Feedback should correct a nominal power trajectory rather than discover the
entire thermal evolution by accumulating error:

```text
P_command = rate_limit(
    clamp(P_feedforward(z, melt_state) + delta_P_feedback, P_min, P_max)
)
```

The first feedforward trajectory comes from reviewed successful runs. Later it
may be updated from validated run data. Any learning result is saved as a new
profile revision and is never silently written into the active profile.

### 5.3a Power basis and the UDC layer

All growth-controller power targets, trims, feedforward values and gains must
use the same legacy indicator basis as the manual ramp:

```text
P_actual = U_measured_percent * I_measured_percent / 100
P_target = bounded mass-rate PI/feedforward request
P_working = slope-limited request moving toward P_target
e_power = P_working - P_actual
V_nominal = bounded UDC feedback output
```

The displayed names are **Working power**, **Actual power**, **Target**.
Working power is a ramped request, not a measured average. Actual power is the
latest U/I-derived indicator, not necessarily percent rated kW. The generator's
PDC readback has its own normalization and is retained separately. UDC nominal
voltage must never be treated as working power. Missing UDC power feedback is
unavailable; it must not fall back to PDC or nominal voltage.

The mass-rate PI must submit its target through the existing session generator
worker. It must not write voltage, create another serial connection or run a
competing ramp. Manual and automatic ownership must be exclusive and checked
again on worker execution. Saturation/limits must feed back to the future
mass-loop anti-windup policy. The present manual layer has no such mass-loop
handover API yet; it must be implemented and reviewed before physical growth.

The current UDC electrical controller uses gain 3 per second, a 0.01-point
power-error deadband and a voltage slew bound of 1 point/second. These are
initial legacy-style test values, not the four proposed mass/mass-rate PI gains
and not values validated on this furnace. In the future profile, PI integrals
use seconds; mass-rate signals are g/hour, so every gain must retain explicit
units. Do not copy numerical PI gains from the other setup. Estimator windows
and gains need response measurements on this furnace and phase-specific review.

The load-change warning is advisory only. It displays status and logs
activation/clearance; it must not change targets, freeze integrators, pause
regulation, stop motion, reset faults or demand acknowledgement. Real safety
interlocks, invalid/stale data, output loss and recording faults are separate
control policies.

### 5.4 Gain scheduling

The controller structure remains the same for all growth sections. If one gain
set cannot cover the full geometry, approved gain sets are selected
automatically from the precomputed schedule and blended smoothly over a
specified transition distance. There is no manual neck/shoulder/body switch.

## 6. Supervisory state machine

### Reviewed alignment before a later explicit restart

The calibration review keeps the proposed geometry fixed and only translates
the measured mass-derived outline along its height axis. It does not resize the
grown material or claim that a matching width uniquely identifies a phase.
Constant-width sections are ambiguous. This is primarily recovery from a
reviewed software interruption with retained seed/melt contact, not a routine
part of changing workspaces.

For a separately approved future restart at selected recipe height `z0`, with
current measured mass `m0`, anchor the future reference as:

```text
M_ref(t) = m0 + M_geometry(z(t)) - M_geometry(z0)
```

Here `M_ref` is the raw-balance reference. The outer loop compares net masses,
so its recalibrated `M_target` is `M_ref - original_seed_baseline`. Raw and net
mass must never be compared directly or offset twice.

The original seed baseline remains available for reporting total net mass; it
is not erased by this new controller reference. The remaining recipe geometry
and nominal rate follow `z0`, while physical motor displacement and travel
limits retain their own unchanged reference. Revised final mass can differ
from the initial target. The current recording/calibration feature saves this
reference information but does not start feedback or send a power command.

The future controller restart requires explicit confirmation, fresh valid
estimator history from the relevant operating regime, reviewed power and travel
limits, and bumpless initialization from current working power. It must not
reuse samples across a pause/gap or blindly replay old integral/output states.
Contact loss, a reference change, mechanical interference, reverse motion or an
uncertain thermal fault calls for a fresh attempt rather than forcing an outline
to match. Software-view navigation must never pause this supervisory runtime.

### Generator fault recovery requirement

On 2026-11-27, the operator requested that the future controller include the
legacy generator recovery behaviour. The exported `Main Trumpf gen Rev PG.vi`
shows: when `Reset auto` is enabled and `Function Fault number` is nonzero,
append a timestamp, issue fault reset (`0x51`, value 1), then request generator
OFF and ON. Both visible wait constants are zero. This branch does not
explicitly save or rewrite the previous power setpoint. Its communication
details still require inspection of `Super communication.vi`.

Retain this as a requested recovery feature, not as an approved blanket restart
policy. A genuine cooling fault must continue to inhibit output. Implementation
requires a manufacturer-supported recovery procedure, verified cooling and
cleared faults before re-enabling, an explicit eligible-fault list, bounded
attempts and delays, and recorded outcomes. Preserve the approved setpoint for
review, but do not blindly replay power or controller integral state. Monitoring
and durable recording must continue throughout recovery, independently of the
visible workspace. No automatic generator reset or restart is implemented by
this requirement entry.

2026-12-15 implementation: automatic reset and restart for a single pending
519/50 only, approved by the persons in charge. The eligible-fault list, retry
delay, bounded attempts (15, 2 s apart, changed from unlimited on 2026-12-16)
and recorded outcomes are implemented. See the README, "Automatic recovery from 51950".

2026-12-02 implementation: the session-owned generator worker now checks faults
before advancing ramps and cancels/latches on faults, lost feedback or unexpected
output loss. Monitoring/recording remain active. Unlocked sessions attempt
block/OFF once, without reset, replay or automatic ON. Manual setup exposes
confirmed zero-setpoint enable and priority OFF using table 8.7 commands. Raw
In this Apple edition the target entry is again a power percentage; 0..4095
remains the nominal-voltage wire encoding, not the operator's power input unit.
The requested legacy blanket reset/restart remains deliberately unimplemented
pending the verified recovery procedure described above. No physical commands
were sent during development; serial tests emulate responses and failures.

New trial snapshots identify power signals with schema 2, save actual/working/
target on the selected power basis and retain raw nominal voltage, separate PDC
and acquisition provenance. Earlier journal events and raw measurements are
never rewritten. Older recordings without identified power-channel meanings
retain generic recorded-channel labels and require review before reuse.

### Process states

PID feedback is subordinate to explicit process states:

```text
IDLE -> MELT_STABILIZATION -> CONTACT -> ATTACHMENT_CONFIRMATION
     -> NECK -> SHOULDER -> BODY -> TAIL -> COMPLETE
```

Any active state may transition to `HOLD`, `ATTACHMENT_SUSPECT`, `FAULT` or
`ABORT`.

Examples of supervisor rules:

- Feedback cannot start until reference mass, translation reference and valid
  estimator history exist.
- Near-zero mass gain while translation is pulling for longer than an approved
  duration is `ATTACHMENT_SUSPECT`, not an ordinary PID error.
- In `ATTACHMENT_SUSPECT`, normal pulling stops and the PID integrators freeze.
  The reviewed recovery procedure decides whether to hold, apply a bounded
  cooling correction, request operator action or abort.
- Loss of balance data, generator feedback or translation feedback freezes
  automatic corrections and enters a defined safe state.
- Power, correction authority, power slope and total accumulated correction
  have independent hard limits.

Recovery actions must be approved separately. Automatic re-immersion is out of
scope for the first version.

## 7. Parameter profiles

Controller profiles are human-readable, versioned JSON documents. A profile
contains:

- identity, revision, author, creation time and review status;
- equipment identity and locked signal conventions;
- material density and geometry;
- estimator settings;
- outer and inner controller gains and authority limits;
- feedforward trajectory;
- gain-schedule transitions;
- safety and fault-detection thresholds;
- explanatory notes and provenance of every tested value.

The program validates a profile before loading it. A run can start only from an
approved and complete profile. The exact profile and its content hash are
copied into the run log so that results are reproducible.

Profiles are immutable during a run. `Save as new revision` creates a new file;
it never overwrites the profile associated with earlier experiments.

## 8. Runtime parameter and GUI architecture

The control worker owns all active controller state. The GUI never writes
shared PID variables directly.

1. The GUI edits a separate draft profile.
2. Validation reports units, ranges, missing values and unsafe combinations.
3. When the process is idle or paused, the GUI sends one immutable
   `ApplyProfile` message.
4. The control worker applies the complete profile between control cycles and
   returns the new revision identifier.
5. Plots consume read-only snapshots and cannot block acquisition or control.

This atomic message design prevents a partially edited gain, redraw event or
GUI exception from corrupting an active growth process. Routine section changes
come from the precomputed schedule, not from live text-box edits.

## 9. Identification and commissioning plan

1. Confirm balance location, sign convention, material density and geometry.
2. Run acquisition and geometry prediction with power control disabled.
3. Replay existing successful and failed logs through the estimator.
4. During an approved stable body-growth test, apply small bounded upward and
   downward power perturbations.
5. Estimate process dead time, gain `dq/dP`, dominant time constant, noise and
   any genuine heating/cooling asymmetry.
6. Fit and review initial PI gains from that identified model.
7. Test the controller against recorded data and a plant simulation.
8. Run in shadow mode: calculate and log commands without sending them.
9. Enable low-authority feedback under continuous supervision.
10. Expand authority or geometry coverage only after reviewing each run.

No numerical gain shall be treated as safe merely because it came from the
legacy logbook. Legacy values are useful comparison data and starting evidence.

## 10. Questions requiring group approval

- What exactly is mounted on the balance?
- Which material density and thermal-property source is authoritative?
- Does increasing generator percentage always reduce mass-growth rate?
- What are approved minimum/maximum power and power slopes?
- How long may mass rate remain near zero before attachment is suspect?
- What is the safe response to suspected detachment?
- Is translation stopped, held, lowered or raised during recovery?
- Which historical runs are considered successful reference runs?
- Are stage-specific gains scientifically necessary, or were they compensating
  for the previous program's architecture?

## 11. Background references

- Ghassempoory et al., “Transfer-function modelling of the Czochralski crystal
  growth process” (1987):
  https://journals.sagepub.com/doi/10.1177/014233128700900308
- “The melt level technique of automatic Czochralski crystal growth; basic
  theory and comparison with the weighing method” (1992):
  https://doi.org/10.1016/0022-0248(92)90093-X
- “Model-predictive control of the Czochralski crystallization process. Part I”
  (1997): https://doi.org/10.1016/S0022-0248(97)00085-7



## Legacy correction table — interpretation of the supplied parameter sheet

This is an inference from the 40 mm recipe table supplied on 6 November 2026,
not a verified reconstruction of the LabVIEW program. No legacy feedback law
has been implemented from these values.

| Phase | Error thresholds | Derivative thresholds | Power correction levels | Time increments |
| --- | --- | --- | --- | --- |
| Neck | 0.05, 0.15, 0.5, 1 | 0.33, 1 | 0.001, 0.002, 0.004 | 0.033, 0.066, 0.1 |
| Shoulder | 0.05, 0.15, 0.5, 1 | 0.33, 1 | 0.002, 0.004, 0.008 | 0.033, 0.066, 0.1 |
| Body | 0.4, 0.9, 1.5, 2 | 0.33, 1 | 0.002, 0.004, 0.008 | 0.05, 0.1, 0.15 |
| Tail | 0.05, 0.15, 0.5, 1 | 0.33, 1 | 0.002, 0.004, 0.008 | 0.033, 0.066, 0.1 |

The headings indicate a stage-dependent, threshold-based incremental corrector:
compare a mass error and a derivative-related quantity with tolerance bands,
then choose a signed power increment and an interval before the next decision.
A candidate description is `u_next = u_current + sign * delta_u`, with the
increment and interval selected from a rule table. This differs from evidence
of an explicit `Kp * e + Ki * integral(e) + Kd * de/dt` PID calculation.
An underlying PID or another calculation could still exist in the missing code.

The four error thresholds, two derivative thresholds and three correction/time
levels do not specify their complete mapping. In particular, it is not valid to
assign each column one-to-one to an error band without the original logic.
A deadband and derivative-based suppression/acceleration of corrections are
plausible, but their exact rules, hysteresis, saturation and accumulation remain
unknown. The derivative might be mass slope, error slope or a normalized slope.
Its units and normalization must be recovered, not guessed.

If the time increments are hours, 0.033/0.066/0.1 correspond to about 2/4/6 min,
and 0.05/0.1/0.15 to 3/6/9 min. The table itself does not state these units.
Power values likewise might be normalized fractions, percentage points or other
units. For example, with a 4095-count full-scale command one count is about
0.02442 percentage points; 0.001 percentage points cannot cause a one-count
change without accumulation. This is a reason to establish the legacy scaling
before drawing conclusions about correction strength.

Compared with the neck, shoulder corrections are twice as large. The body uses
larger absolute error thresholds and longer listed intervals. The two mirrored
positive/negative parameter lists described by the user are consistent with
separate branches for correction direction. They do not establish that hardware
limitations required redundant entry. Confirm the actual branch rules and units
from the LabVIEW diagram or original developer before using this interpretation
for any new controller or numerical tuning.


## Published models reviewed on 6 November 2026

These are design references, not validated CaWO4 parameters or implemented
control algorithms. Bibliographic years below come from the publications,
not search-engine crawl dates.

- **Winkler, Neubert and Rudolph (2013), A Review of the Automation of the
  Czochralski Crystal Growth Process**, Acta Physica Polonica A 124, 181–192,
  [DOI / full text](https://przyrbwn.icm.edu.pl/APP/PDF/124/a124z2p03.pdf).
  Reviews reduced models, feedforward, feedback and state estimation. Meniscus
  forces complicate weighing and may produce inverse signal responses,
  especially during diameter changes. Our takeaway: identify thermal delay and
  measurement dynamics before choosing loop bandwidth or differentiating mass.
- **Winkler, Neubert and Rudolph (2010), Nonlinear model-based control of the
  Czochralski process I: Motivation, modeling and feedback controller design**,
  J. Crystal Growth 312, 1005–1018,
  [DOI](https://doi.org/10.1016/j.jcrysgro.2009.12.074).
  The authors combine a hydrodynamic/geometric model with conventional feedback
  instead of requiring a fully known furnace model. This is a useful architecture
  reference, not proof that our proposed mass/rate PI cascade is already tuned.
- **Winkler, Neubert and Rudolph (2010), Part II: Reconstruction of crystal
  radius and growth rate from the weighing signal**, J. Crystal Growth 312,
  1019–1028, [publisher abstract and introduction](https://www.sciencedirect.com/science/article/abs/pii/S0022024809011841),
  [DOI](https://doi.org/10.1016/j.jcrysgro.2009.12.073).
  Develops a nonlinear observer for radius, slope and growth rate, including
  changing conical stages. It highlights surface-tension/hydrostatic influences
  on load-cell force. Our current circular-equivalent outline is a simpler
  approximation; stationary mass changes must not be presented as measured height.
- **Shah and Klemenz (2006), Adaptive Control System for Czochralski Growth of
  Large-diameter Langasite-type Crystals**, IEEE International Frequency Control
  Symposium, [author paper](https://engineering.purdue.edu/oxidemems/conferences/fcs2006/PDFs/Papers/034_6198.pdf),
  [DOI](https://doi.org/10.1109/FREQ.2006.275377).
  Reports a two-stage model-reference adaptive scheme for RF-heated oxide growth.
  It uses weighing in the primary loop and temperature feedback in the secondary
  loop. The changing thermal process and delay motivate separate models. We do
  not currently have that temperature measurement, so its inner loop or gains
  cannot simply be copied into our PDC-controlled furnace.

Our proposed next step remains a conservative, experimentally identified PI
cascade with feedforward, anti-windup and reviewed authority/ramp limits. A
future reduced-order observer may improve shape inference. Adaptive control or
MPC should follow demonstrated model quality rather than replace identification.
No literature coefficients have been written into the live equipment settings.
