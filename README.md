# CZ Control · Apple design

**Windows lab PC** — [Install the offline update ZIP and roll back if needed](docs/windows-lab.md).
The managed shortcut follows the selected version without a GitHub login.
Automatic mass-based regulation on physical equipment is disabled in this preview.

## Apple design UDC control update — 9 December 2026

Only this removable edition uses the new desktop UDC power-feedback controller.

Growth measurement preparation now defaults to **2 balance readings/s** and a
**30-second, time-based mass-slope fit**. The session owns this passive estimate,
independent of plot lookback, point limits and workspace navigation. Recordings
retain all raw readings plus derived fit status/count/span/slope/noise and the
sampling settings. New trial references retain those settings too. The
unfinished Controller settings area displays the planned rate and window;
physical mass-based growth regulation remains disabled. The initial window
still needs experimental validation, especially during slow neck growth.
The original CZ Control copy is unchanged. See [UDC control and load warning](docs/udc-control.md)
for the power basis, independent voltage/power ceilings, ramp behaviour, recording,
and verification limits. Desktop targets are percentages again. The low-level
PDC CLI remains available separately; its commands below describe that CLI.

> On the original Mac, open the local `CZ apple design.app`. A fresh clone uses `python launch.py`.
> Start with `START HERE.txt`. The original setup documentation follows below;
> use the edition launcher (or `python launch.py`) to ensure you run this copy.
> Design changes and verification: [Design review](docs/apple-design-review.md).

# Czochralski furnace control

Python control software for the furnace current generator, precision mass
scale, rotation motor, and translation motor.

## Integrated desktop dashboard

Launch the first GUI in its safe simulator mode:

```shell
cz-control-gui
```

The simulator exposes every control and is the recommended place to explore
the layout. Generator actual power, generator target power, and balance weight
share one live dual-axis plot. Each Y axis expands immediately when data moves
outside the visible range and contracts gradually when the signal becomes
quiet, avoiding a distracting rescale on every sample. The dashboard also has
generator ramp, balance tare, translation, and rotation cards. Each instrument
has one dedicated worker; the GUI thread only displays immutable snapshots and
therefore never waits for serial or Ethernet communication.

The light interface uses shared readable font sizes: 13 pt body text, 14 pt
inputs, 18–22 pt instrument readings, and 12 pt chart ticks/legends. The chart
title has its own row and the legend wraps below it as the window narrows;
axis gutters adapt to the measured tick-label widths. Device cards use two
columns when space permits and otherwise stack in one scrollable column.
Connection setup is also resizable and scrollable so larger text does not
hide fields or buttons on smaller screens.

The four control cards use compact per-device status lamps instead of a
separate status strip. Translation has two operator-selectable layouts:
**Manual** provides hold-to-move Up/Down controls, while **Auto** performs a
confirmed absolute move. Both use 1–120 mm/min and show a prominent live speed
class: slow (1–10), moderate (above 10–100), or fast (above 100–120).
Manual hold-to-move has no elapsed-time cutoff. It continues while the arrow
is held, until release, pointer leave, Stop, a reached travel endpoint or a
blocking limit/fault. The measured software endpoints and hardware switches
remain enforced; removing the old five-second timer does not remove them.

The translation card keeps the same layout when switching Manual/Auto.
Stacked hold-to-move arrows sit on the left and are disabled in Auto; speed
and target controls occupy a stable central area. A read-only vertical ruler
on the right labels the upper/lower travel limits and follows the controller's
measured position with a floating horizontal marker. Out-of-range readings
are shown in red at the nearest endpoint with their actual value. The ruler
updates when calibration changes the zero reference, and stale readings are
muted after communication errors. Switching modes preserves entered values
and stops an active held jog before changing the controls.

**Step** mode supports supervised staged seed insertion. Selecting it asks for
confirmation, then opens a setup dialog that reads a fresh controller position
and accepts an absolute target and moving speed (1–120 mm/min, initially 1).
Reviewing the plan reads the axis again; a final confirmation shows the start,
target, quantized speed, number of moves and estimated duration. Selecting the
mode or opening setup never starts motion.

The sequence moves downward only, at most 10 mm per segment, with a 90-second
stationary pause **between** segments. Two consecutive stopped readings at the
waypoint confirm arrival before the pause starts. The final segment is shortened
to reach the quantized target, with no extra final pause. The card shows the
current segment and the pause countdown, while other instruments keep polling.
Normal travel limits are enforced on the initial position, target and every
waypoint; a changed reference/position/plan invalidates the approval.

The scheduler runs in the translation worker, never sleeps inside the GUI,
and issues only one bounded segment at a time. Stop immediately cancels the
remaining plan and requests an axis stop without a further confirmation. Mode
changes and calibration are locked during execution. Controller errors, missing
feedback, unexpected upward motion/position jumps, overshoot, excessive reported
speed, movement during a pause, arrival timeout or a missing GUI heartbeat cancel
the sequence and attempt a stop. Reconnection and application shutdown cancel
the plan; it never resumes automatically. A failed stop remains unconfirmed until
fresh stationary feedback is available. Software cannot guarantee a physical
stop after a broken connection, and reported position is the controller counter,
not an independent seed-position or temperature measurement. The 10 mm / 90 s
recipe needs experimental validation for the material and furnace.

The balance card includes a fixed pointer over a rotating graduated dial driven
by received balance values; the precise numerical weight remains above it.
The dial labels its 0.02-unit minor ticks, mutes stale readings, and does not
invent simulated fluctuations. **Tare balance** sits below the dial. Demo
translation motion now advances over time, so staged moves and arrival/pause
behaviour can be reviewed without hardware. Demo reference changes rebase its
local ruler/range only; they never overwrite persisted physical travel limits.

Normal Manual and Auto movement is locked to the measured physical range of
−300 to +20 mm in the current reference frame. Those values are read-only in
Connection setup. Manual motion targets the relevant endpoint and Auto rejects
out-of-range targets before sending a command.

The **Tools → Translation calibration…** menu opens a dedicated maintenance
window with live controller position, fixed 120 mm/min hold-to-move controls,
and a confirmed **Set current position as 0 mm** action. Calibration motion is
allowed before software travel limits are known and must remain visually
supervised. It stops when the hold button is released or the pointer leaves it.
Once limits are configured, changing the zero reference automatically rebases
their numerical distances so they continue to represent the same physical
upper and lower endpoints.

Calibration is modal. After calibration motion stops, the GUI waits for a new
position reading and refuses to close the calibration window while the axis is
outside its locked range. It reports which direction and boundary are needed.
At application or session startup, all normal device commands remain interlocked
until the first translation reading is checked. If the axis starts outside the
range, the GUI selects the nearest boundary, asks the operator to confirm, and
returns the axis at 10 mm/min before unlocking the rest of the dashboard.

Physical translation loads the group's agreed switch configuration automatically:
upper switch → Input 2 → native negative limit, lower switch → Input 3 → native
positive limit, polarity 1, and directional stop mode LM=1. Native positive
travel is downward; the GUI uses positive upward. With physical controls allowed,
the first worker poll reads the controller identity/settings and, if needed,
loads only IS=2,3,1, IS=3,2,1, and LM=1. The axis must be stationary,
both switches released, and faults acknowledged before a configuration write.
Readback must match before normal translation is available. No test moves,
zero changes, error clearing, or motor-wide nonvolatile save (S) are part of
automatic loading. Input 4, AS, MS, EE, motion speeds and the reference are
unchanged. Normal software travel bounds remain enforced.

The local profile at ~/.config/cz-control/translation-hardware-safety.json records
the motor part number, serial number, firmware and accepted configuration.
New default records use schema 2 with basis operator_accepted, an adoption
timestamp and **empty physical-test records**. They do not claim that
commissioning tests were performed. Existing schema-1 profiles with genuine
signal/stopping-test history remain supported and retain that history.
An already correct configuration is not rewritten. On a later connection,
lost IS/LM assignments on the same identified motor can be restored automatically
when physical controls are allowed. Monitor-only mode never writes to the motor.

AS=0, MS=256, EE=0 and LMDCE42 firmware 5.014 or newer are still required; these
calibrated unit settings are never automatically changed. A different saved
motor identity/firmware, corrupt profile, failed readback or local-profile save
failure keeps motion locked for deliberate review/repair. Configuration drift
**after** startup stops/latches the axis rather than silently reloading settings.
Each motion and polling cycle continues to verify the configuration. A reached
switch cancels Step insertion and stale queued requests; Stop remains available.
An ordinary upper switch blocks **Up** only; a lower switch blocks **Down** only.
The other arrow remains available for a fresh move away, including while the
switch is pressed. Once released and stopped, the known limit error (83/84) is
acknowledged automatically and both directions become available. An interrupted
move/hold/Step sequence never restarts merely because a switch releases. Pulses
captured only in the controller's error register also cancel old queued motion.
Both switches active, unrelated controller faults, changed configuration and
communication failures remain global faults requiring explicit review/acknowledgement.
Repeated identical polling failures are reported once until feedback recovers.
Calibration follows the same directional switch restrictions.

**Tools → Translation safety setup…** is a maintenance/recovery tool, not a
required normal-startup workflow. Its **Restore agreed settings…** action repairs
a lost/corrupt local setup or exits optional commissioning mode after a fresh
identity-bound confirmation. It does not require a repeated series of switch
tests. The main arrows handle ordinary directional limit retreats. The maintenance
tool also retains explicit bounded recovery and acknowledgement for latched faults
and optional commissioning. Both switches active or a non-limit controller fault
blocks that recovery. There is no automatic reversal or interrupted-sequence restart.

**Show optional commissioning checks** retains the more detailed diagnostic
workflow for maintenance: apply assignments, perform the stationary signal
checks and then supervised stopping checks, and save a tested profile. Starting
this workflow locks normal translation until its tests are saved or the agreed
setup is restored. Each stop check uses 1 mm/min, at most 0.2 mm travel and a 5 s
monitoring timeout. A host Stop or timeout never counts as a passed controller
stop. The separately confirmed tested-profile save sends S, which stores ALL
current working parameters in the motor; automatic loading deliberately does
not send it. Reconnect after a controlled power cycle to check retention; the
application never power-cycles the motor.

Software bounds rebase when the zero reference changes and remain separate from
physical switch trip positions/stopping clearance. The directional behavior follows
the controller's [LM=1 limit-stop mode](https://www.novantaims.com/downloads/manuals/MCode.pdf)
(LM section). Reading settings verifies
configuration, not continuing electrical health or physical stopping performance.
The raw TranslationController remains a low-level interface; applications
issuing motion should use GuardedTranslationAxis as the GUI and CLI do.


The GUI remembers confirmed serial ports and the translation Ethernet host/TCP
port in `~/.config/cz-control/device-addresses.json` (under the user's home
folder on both macOS and Windows). At startup and when connecting to physical
devices, it first verifies those endpoints with their own read-only protocol
queries. A healthy serial device is not searched again; only missing or failed
roles trigger serial discovery. A verified translation address skips Ethernet
broadcast/subnet discovery entirely. Explicit command-line addresses take
precedence over saved addresses.

The background checks keep the GUI responsive. Demo remains the default at
startup; remembered addresses never restore physical-control permissions or
operating settings. Offline devices retain their last confirmed addresses on
disk, and cancelled or ambiguous discovery results do not overwrite them.
Successful replacement ports are saved automatically. An unreadable address
file is reported and ignored, so discovery can recover.

You can request a full scan at any time with **Connection setup → Detect
devices**, for example after changing USB adapters. It recognizes the TRUMPF
generator, Maxon DES rotation controller, Mettler balance, and Lexium MDrive
translation controller by their protocol responses. It replaces stale port
names and fills verified addresses into the panel; review the results and
choose **Connect physical** to use them. Discovery does not connect a new
control session or unlock controls automatically.

Discovery supports macOS `/dev/cu.…` names and Windows `COM…` names, including
serial ports without USB metadata. It uses the generator nominal-value
read, Maxon version read, and balance `I2` identity query. Network discovery
lists active IPv4 adapters (USB Ethernet and Wi-Fi included), sends a read-only
MCode `PR PN` UDP query on each, and verifies candidate controllers over TCP
using `PR PN`, `PR VR`, `PR MS`, and `PR EE`. It never sends enable, motion,
tare, reset, configuration-write, setpoint-write, or generator-on commands.

The scan runs off the GUI thread, shows progress, and can be cancelled. Missing
devices and multiple matches are reported instead of guessing an assignment.
Serial ports already owned by physical monitoring workers are skipped, and an
active translation TCP connection is not reopened. For a complete rescan of
those connections, switch to Demo first. The result panel shows every serial
port name, active IPv4 adapter address when enumerated, and identified device.

The TCP search includes the configured translation address, the factory
`192.168.33.1:503` endpoint, and hosts on attached subnets. For subnets larger
than 1024 addresses it limits the TCP fallback to each adapter's local `/24`;
UDP discovery still queries the full subnet. A configured alternate TCP port
is tried before port 503, sequentially per host. A device must answer the
identity queries to be assigned; an open TCP port alone is insufficient.
Network enumeration uses `psutil`, already included in `environment.yml` and
now a package dependency, without platform-specific command-line tools.

Generator discovery uses the same `00 C3 00 00 C3` nominal-value query as the
original verification script. One valid response with the correct address,
function and checksum identifies it; a subsequent regulation-mode read is not
required. Each attempt allows 0.75 seconds for the reply, with one fresh-port
retry. Remaining unidentified ports show their generator probe errors in the
scan report, including timeouts and invalid checksums.

Discovery cannot repair an incompatible adapter IP configuration. If the
replacement Ethernet adapter has a self-assigned `169.254.…` address, set an
unused address such as `192.168.33.2` on that adapter to reach the default
controller at `192.168.33.1` (never give the computer the controller's address).
The panel reports this possibility when no controller is found. Windows
firewall or macOS Local Network permissions may also affect discovery.
The scan does not modify computer networking or device settings.

Connection setup also has a **Network setup help…** button. A missing
translation controller displays a prominent prompt to open it. The guide
shows adapter addresses from the last scan, explains the difference between
the computer's Ethernet IP and the motor controller's IP, provides macOS or
Windows instructions with example static-address values, and explains how
to retry discovery. Instructions can be copied. A custom controller address
is preserved in the guide; factory-address examples are explicitly labelled.

Use **Connection setup** in the header to switch between Demo and Physical
mode without restarting the application. The dialog remembers the configured
ports, controller address, travel limits, and power ceiling. Switching sessions
stops the old device workers before starting the new ones; late messages from
the old session are isolated from the new display.

Physical mode starts **monitor-only**. This example connects the known
translation controller and the currently identified generator while leaving
all state-changing controls disabled:

```shell
cz-control-gui --physical \
  --generator-port /dev/cu.usbserial-21320 \
  --translation-host 192.168.33.1
```

You can also supply known balance and rotation ports with `--balance-port` and
`--rotation-port`; on Windows these can be values such as `COM5` and `COM6`.

Physical commands require the explicit `--allow-controls` option. Generator
power remains limited by `--max-power` (5% by default). Mode changes remain
separate; generator output can now be explicitly enabled at zero setpoint from
Manual setup. Generator, tare, absolute-position, and
reference-changing actions require confirmation. The main dashboard's
hold-to-move translation and supervised calibration have no elapsed-time cutoff.
Normal dashboard movement still stops at its measured software endpoints:

```shell
cz-control-gui --physical --allow-controls \
  --generator-port /dev/cu.usbserial-21320 \
  --translation-host 192.168.33.1
```

## Workspace continuity

**Manual setup**, **Growth control**, and **Material prep** are persistent views of
the same application session. Switching between them changes visibility only:
it never reconnects devices, stops/restarts a worker, resets a ramp or Step
sequence, clears telemetry, or changes the process time base. Step insertion
continues while another workspace is visible; its GUI heartbeat and all safety
checks continue in the application event pump. Explicit Stop, disconnect,
shutdown and safety faults retain their normal behavior.

Device I/O and ramp/Step scheduling belong to the session's device workers,
independently of the active panel. Each worker publishes measurements once to
the shared `SessionBackend`, which owns the latest readings, recent histories
and recording stream. Panels consume these shared measurements; they never
open a second instrument connection or create a second sampling loop. Future
growth controllers must use this same runtime ownership and the readings'
acquisition timestamps and health state, as documented in `AGENTS.md`.
Regression tests exercise active ramps, Step dwell timing, background polling,
recording and reading continuity across navigation.

Only the visible trend chart is painted, at most four times per second. Returning
to Manual setup displays the current shared history. The rotation illustration
also stops drawing while hidden. Its rotor and bar use the reported mean RPM;
the blue marker represents requested RPM. This is a speed illustration, not an
encoder measurement of angular position. It freezes and greys when readings
become stale; the numeric reported speed remains unchanged.

## Continuous recording and bounded memory

Each connected session has a separate SQLite recording. Physical recordings
are retained in `local-data/recordings` inside the Apple design folder on both macOS and Windows; use
`cz-control-gui --recording-dir PATH` to select another local directory. Demo
uses an isolated temporary directory and deletes it after its session closes,
even when `--recording-dir` is supplied. Modes are recorded explicitly. The
header's recording button opens the current file's history and can also open
previous recordings without reading any instrument.

Workers timestamp each reading at acquisition with UTC and a monotonic clock.
The database stores those readings, device states/errors, command requests and
results, operator actions and session configuration. Decimal values retain
their exact string representation in the raw JSON payload. Numeric trends store
balance values in grams, generator actual/setpoint power, translation position
and rotation RPM. Invalid or unsupported measurements are flagged in the raw
record and do not replace the last valid shared reading.

RAM use does not grow with run duration: recent histories retain at most 900
points per channel, GUI measurements are coalesced to the latest per device,
and all notification and recording queues have explicit limits. Every acquired
reading is offered to the recorder before GUI coalescing. A separate writer
thread commits batches at least once per second during normal operation, using
SQLite WAL and FULL synchronous mode. Shutdown stops workers before flushing
their final events and closing the database. A crash or power loss can still
lose an uncommitted batch; an interrupted run is marked as not cleanly closed.

The recording backlog is limited to 5,000 events. A full backlog or disk error
raises a persistent recording fault and rejected-record count; device workers
do not block waiting for disk space. An interface notification overflow is
reported separately from a recording fault. Recording faults currently warn
the operator and do not automatically change heater output. The future growth
controller needs an explicit policy for recording and stale-measurement faults.

Historical queries run on a background thread and return at most 2,000 points
per displayed channel. Long ranges use minimum/maximum buckets plus endpoints
to retain excursions while bounding the plot data. Full acquired data remains
in the database. Disk usage grows with run duration, so provide sufficient local
storage for a multi-day experiment.

Normal device command queues are capped at 64 requests. Stop requests use a
separate priority path and cancel pending ordinary commands before execution,
so a queued movement cannot restart immediately after a Stop.

## Demo growth workflow (no controller)

In **Growth control**, choose a target weight and a demo scenario, then use the
round **Start regulation** button next to the profile. A styled dialog asks for a
trial name (1–80 characters) before confirmation. Each trial gets a unique ID and
a portable timestamp/name/ID log stem in its start metadata. The current demo
still uses temporary session recording; per-trial physical output files remain
part of the future controller work. Confirmation freezes that plan, acknowledges
seed/melt stabilisation and opens the growth dashboard.
**Physical start is disabled:** this version implements no PID, generator
modulation or automatic growth commands. All growth playback telemetry is
synthetic. Manual setup remains visible for monitoring but its editable fields,
motion modes and all manual command submissions, including Stop/Hold, are locked.
Use End demo in Growth control to stop playback and restore manual editing.
Hardware interlocks and application shutdown remain independent of this UI lock.
Connection changes and calibration are unavailable during playback.

The session owns the virtual clock and projects simulated readings through the
existing device workers into the same shared backend. There is no second device
sampler and no panel-owned process timer. The growth panel draws only while
visible, at most twice per second. Recent fit data is capped at 4,096 samples;
the entire-run overview uses at most 1,025 time buckets with bounded extrema and
endpoints. The estimated profile retains at most 1,024 sections. Calendar windows
only display immutable stage dates and never acquire devices or affect timing.

Before starting, **Plan start time…** below the circular Start regulation button
opens an independent, non-modal calendar. Enter a date, 24-hour time and timezone
(normally detected from the computer), then Preview. It reads the current growth
settings, including any pending fill/weight edit, and shows the expected stage
periods and exact start/finish times. Compare candidate starts without creating a
trial or touching devices, controllers, clocks or recording. Daylight-saving
changes preserve real elapsed growth hours; nonexistent local times are rejected
and a repeated hour has an explicit first/second occurrence selector.
**Export landscape PDF…** saves an A4 landscape month calendar with stage colours,
the plan quantities and a detailed stage timetable, one page per month touched by
the plan. PDF generation runs off the GUI thread and writes the finished file
atomically. Preparation, cooling and interruptions are excluded. This is a
planning aid, not an automatic scheduled start. PDF/timezone support uses the
declared `reportlab`, `tzlocal` and `tzdata` dependencies on macOS and Windows.

The top plot starts with a six-hour view suited to slow early mass gain. It shows
power, synthetic target, net grown mass and the predicted mass curve, with local
date/time labels. Full plan shows the complete prediction; Since start shows the
acquired interval; Last X h follows recent growth. The adjacent +/− buttons change
X by one whole hour (minimum 1), update the button label and immediately follow
that duration. Mouse navigation remains available on this overview. Numbered, coloured stage-start
lines match the stage calendar. Mouse wheel/trackpad zooms and dragging pans.
The lower mass plot displays separate dots and a centred linear regression fitted
to exactly those visible dots, with point count and residual RMS. Enter a positive
lookback period in seconds (default 21,600 = 6 hours), then press Apply or Return.
It continuously follows that many seconds ago through now, clipped at run start,
and rescales vertically to the visible values. Invalid input preserves the last
applied period. The regression plot has no mouse zoom, pan or double-click reset;
the overview retains its navigation controls. Older samples use the bounded overview; at most
1,000 representative dots are displayed and fitted. This is a presentation fit,
independent of the backend's six-hour profile estimate and future control inputs.
Baseline mass is captured at start, without taring the simulated balance.
Demo periods use accelerated growth-time seconds. At 3600× playback, a half-second
sampling interval represents 1800 growth seconds. For short fitting periods such
as 120 seconds, reduce playback to 60×. At least
three visible samples are required; the graph never invents intermediate readings.

Prediction integrates the saved circular cross-sectional profile at constant
pulling speed. Diameter estimation uses `d = 2 sqrt(1000 × dm/dt / (π ρ v))`,
with mass rate in g/h, density in g/cm³, pulling in mm/h and diameter in mm.
Negative fitted rates do not produce a diameter. Dashed lines show the frozen
plan; solid segments show estimates only where samples support a fit. This
approximation excludes buoyancy, meniscus forces and melt-level changes, and
cannot detect asymmetry or contact. The blue horizontal bar follows nominal
pulled height. Progress and remaining hours are nominal plan values.

To exercise the GUI without equipment:

1. Select **Ideal growth**, start, and use 3600× playback (one real second per
   growth hour). Change workspaces and open Stage calendar while it runs.
2. Use Last 6 h on the overview and enter the regression lookback in seconds;
   pause/resume and change playback
   speed. Next stage jumps forward, resets the local fit, and leaves a visible
   gap rather than inventing measured samples across the jump.
3. End the demo, return to the plan and try Slower growth, Flat mass or Noisy
   balance. No controller reacts to these scenarios.
4. Try closing the main window and decline: the session continues. Confirming
   exit stops workers and flushes physical recordings, then removes temporary
   demo telemetry. Demo playback reaching its end stays on screen for inspection
   until End demo or Back to plan releases manual editing. Back to plan is a
   demo-only control and cannot be invoked in physical mode. A future physical
   process must be manually stopped before returning to planning.

The parameter card uses compact aligned label/value rows in its upper half,
with larger coloured power readouts and stable value-column widths. Its lower
half is reserved for future controller settings. The crystal panel also shows
percentage of planned height. Reference dashes are drawn above the selected
filled profile and the mass-derived outline, including when the selected target
exceeds the saved reference size.

## Named growth trials and reference calibration

Open **Growth control → Trial record / Calibrate…** from either the planner or
playback dashboard. This is a recording/reference workflow: physical growth
regulation remains disabled. Reference actions do not move the motor, tare the
balance or restore a controller state. A separate, explicitly confirmed manual
UDC power-feedback card can adjust power through the existing generator worker.

### Saved trial settings and measurements

**Confirm & record trial…** freezes the selected plan and records a named trial
in the current session SQLite database. The initial slider plan supplies its
crucible, required equivalent charge, target mass, geometry and timings without
re-entry. Optionally tick **Also record a weighed charge** and select its basis
(host-equivalent mass, raw precursor mixture or calcined charge). Without a
separate weighing, the log explicitly marks actual loaded mass as unrecorded
rather than falsely labeling a calculated value as a measurement. Entering an
actual mass never silently changes the target or yield.
The record includes:

- Trial name/unique ID, operator, notes, software version and demo/physical mode.
- Actual loaded charge and its basis, planned equivalent charge, target crystal
  mass, crucible capacity/size, fill, density, yield, frozen recipe, stage
  dimensions/timings and pull/rotation settings.
- Explicit geometry model/version and width convention. Both prediction and
  reconstruction retain circular-v1 until the faceting model is resolved.
- Original exact mass baseline, measured motor position, calibrated travel
  bounds, hardware-limit configuration/identity, connection settings and
  generator operating/regulation mode and powers at the reference.
- Continuous device readings, acquisition UTC/monotonic timestamps, sample
  sequences, device errors/states and operator command events in the existing
  session recording. Journal anchors link to exact acquisition payload hashes.
- Every stopped-review marker, recalibration, reason, old/new linked references,
  revised remaining mass/timing and explicit named-trial end. The original
  seed baseline and raw measurements are never overwritten.

In physical mode the SQLite recording is retained under
`local-data/recordings` inside the Apple design folder. Trial name/ID identify its events within that
session; the session file may contain several trials and preparation readings.
Demo recordings remain temporary and are deleted on normal close.

**Export trial…** explicitly creates a timestamp/name/ID ZIP archive containing
consistent SQLite online-backup snapshots, a frozen JSON manifest and streamed
measurement CSVs. It includes whole source sessions, including preparation and
pauses, rather than filtering to regulation-on intervals. Linked previous
sessions must remain available and match the saved history links. Export is
performed off Tk, uses bounded memory, and publishes its completed archive
atomically. It does not edit source recordings. Exporting a demo is an explicit
user action; no archive is created automatically.

### Attached-growth recalibration

After loss of seed/melt attachment, start a fresh attempt from seed introduction.
For retained attachment, stop regulation and translation using the appropriate
controls, then **Mark regulation stopped** to record a pause anchor. That button
records the operator's confirmation; it does not itself stop equipment. Device
acquisition and disk recording continue in every workspace and through the pause.

Open a previous recording read-only or select the current named trial. Preview
its measurements in a separate bounded history window. The profile loads a
mass-derived circular-equivalent outline from the raw log in a background task.
The dashed proposed shape stays fixed. Drag the blue reference line or enter a
recipe height: this translates the estimated outline vertically, without changing
its widths, the frozen plan, or any motor coordinate. The selected line represents
where the recorded pull tip would lie in recipe coordinates after alignment.
The earlier measured physical progress remains separate and is shown numerically.

The shape fit period defaults to 3600 seconds and is adjustable from 60 to
86400 seconds. Each section fits all valid original mass observations against
measured pull displacement; only the bounded drawing output is condensed into
at most 512 spatial buckets. No device is sampled by this window. Stopped,
reverse, stale/unpaired, unstable and missing intervals are not extrapolated.
Fitted widths describe section midpoints, not a precisely known current tip;
the equivalent-width and width-mismatch readouts retain that limitation.
A constant-width neck or body cannot uniquely identify height: the software
does not automatically snap the profile to a matching diameter. Use the wider
shape history, measured displacement and operator observations. Neither contact
nor the actual transverse boundary can be certified from mass alone.

Before **Save alignment · keep stopped…**, explicitly confirm retained contact,
stopped regulation/translation, unchanged balance tare and unchanged motor zero,
and enter a reason. The preview shows remaining length/time and the revised
final grown mass. At Apply, the backend reopens/revalidates the source journal
and takes fresh validated balance, translation and generator readings. It rejects
stale/error readings, active translation/ramp, changed motor identity/scaling,
changed limits, a detected tare/zero change, an unhealthy recording, a stale
review revision or insufficient remaining upward travel (including a 1 mm margin).
The current hardware-limit readback must allow upward motion in physical mode.
Cross-session tare/zero continuity still requires the operator's verification.
The source observation prefixes used for the outline are checksummed and
rechecked off Tk at Apply. New mass samples during the review remain recorded;
the mass anchor is refreshed at Apply. Movement of more than 0.005 mm since the
review requires reloading/re-aligning the estimate instead of using a stale tip.
Only a height offset, fitting/provenance details and mismatch metrics are added
to the calibration event; full outline arrays are not duplicated into each event.

This recovery is intended for a reviewed software/UI interruption, a telemetry
interruption with independently verified contact, or a deliberate phase-reference
correction. A logged tare/motor-zero change, reverse motion, hardware-limit trip
or generator fault blocks GUI shape alignment. For lost attachment, collision,
an uncertain power/cooling incident or an untrustworthy reference, use **Start
fresh attempt instead…** and prepare a new seed. This ends only the current
named trial record; it does not move equipment, restore outputs or erase logs.
Workspace switching itself must never require recovery: acquisition, recording
and future regulation remain session-owned and independent of visible panels.

A committed calibration appends a new reference segment anchored at the mass
and position measured at Apply. It preserves the original baseline, the mass
change during the pause and the full past trace. Keeping the remaining recipe
shape may change the final predicted mass; it does not promise the original
target mass will still be reached. The segment records new stage dates/times,
a fresh estimation-window boundary and the requirement for a separately
confirmed controller restart. The future physical controller must implement a
bumpless handover from current power; no output or old integral state is replayed
by this feature.

If pulling continued during a pause, measured displacement advances physical
progress. If mass changed without pulling, the change is recorded without
inventing extra height: radial growth, remelting and interface-force changes
cannot be separated from mass alone. Moving the recipe marker cannot change
motor zero or hardware travel limits. A trial review dialog or workspace switch
never owns or pauses acquisition, recording or safety monitoring.

### Calibration while the physical process continues

The header explicitly separates **Regulation**, **Monitoring** and **Recording**.
Stopping feedback never stops acquisition or logging. Live mass, mass slope and
actual/working/target power refresh from the shared backend every 0.5 seconds,
even while historical queries, exports or calibration commits are in progress.
No window owns a second sampler. Stale feedback is shown explicitly and blocks
new manual ramps and reference commits; priority Hold remains available.

An amber marker shows **mass-equivalent recipe progress**, distinct from measured
pull displacement. Choosing a height anchors this model at the current mass.
If mass then changes, the marker updates by inverting the frozen recipe's mass
curve. **Follow mass model (not measured height)** optionally lets the selected
recipe line follow that marker. It is off by default: radial growth, melting,
meniscus forces and axial growth cannot be separated from mass alone while
pulling is stationary. The inferred width outline is not fabricated to explain
such a change. It refreshes in a background task when new pull displacement is
available, at most once per 30 seconds, with only one query active at a time.

At Apply the live model anchor, reference epochs and source evidence are checked.
If model-follow was selected, its recipe height is recomputed from the mass
measured at Apply, including changes while the confirmation dialog was open.
That model-based choice and its anchor are saved explicitly. Physical height,
motor zero, original seed baseline and earlier measurements remain unchanged.
Monitoring and numerical readouts continue while confirmation is pending.

**Manual generator · UDC power feedback** is available in the calibration window. It shares the
existing connection and serial worker; no reconnect or second port owner is
created. Enter a power-indicator target (%) and positive
slope (%/hour), confirm stopped PID/manual
ownership, and confirm the physical command. Normal power limits, unlocked-write
permissions, fresh monitoring, readiness and UDC/serial-remote checks apply.
Power ownership is checked again after confirmation and on worker execution.
The program does not automatically change generator mode or switch output ON/OFF.
Commands, ramp targets and slopes are recorded with calibration origin.
**Hold ramp…** uses the priority path and leaves acquisition active. A running
ramp continues independently of this window and its visibility; closing the
window asks whether to leave that ramp running. Hold or finish the ramp before
saving the reference; its fresh power readings become the later restart anchor.

### Recording integrity and current limits

Trial mutations are serialized, committed through the existing single SQLite
writer, and acknowledged only after a FULL-synchronous commit. A failed/unknown
commit is shown as an error, not a successful calibration. Journal revisions
are linked with checksums and frozen-settings hashes; referenced acquisition
payloads are checked when reviewing. These detect accidental modification and
broken links, not deliberate malicious rewriting. Missing linked source files
or incomplete recordings block calibration/export rather than silently omitting
history. Keep the original linked logs with the trial archive.

Queries, exports and commit waits run off Tk. In-memory journal review retains
only the latest state of at most 100 trials and scans at most 10,000 journal
events; telemetry remains in SQLite and bounded backend buffers. Closing the
review window does not end a trial. End the named trial explicitly before
switching device sessions; normal application exit flushes the session, and
opening a log never automatically resumes a stopped process.

Decoded telemetry is not yet a complete controller recovery checkpoint. Raw
motor counters/raw generator setpoint codes and future PID states, errors,
clamps and fit statistics need explicit support when the physical controller is
implemented. No calibration/import feature enables physical regulation today.

### Proposed faceted geometry model

The current software uses circular sections; this remains an approximation.
For a faceted crystal the primary inferred quantity should be section area,
`A ≈ (dm/dt)/(ρ v)` with consistent units and the existing pull/interface-motion
assumptions. Mass does not uniquely identify the transverse boundary. Keep a
separate shape model, for example `A(z) = k(z) × W(z)^2`, with an explicit width
definition and calibrated faceting factor. Circular sections have `k = π/4`;
an ideal square has `k = 1` if W is its side or `k = 1/2` if W is its diagonal.
Rounded/faceted sections need measurements to select an appropriate factor.
An equivalent-area diameter is a useful proxy, not a measured facet width.

The supplied Nassau and Broyer paper (Paper I, Figure 3, printed page 3066)
shows an approximately rounded-square section for c-axis growth, with the
in-plane a axes pointing towards its corners. The accompanying text says
convection can make the section more circular, particularly when crystal width
exceeds about half the crucible diameter. The figure does not provide a numeric
rounding factor. The review drawing is in
`output/growth-geometry/cawo4_horizontal_section_review.png` (also SVG).
Its rounding is illustrative. The user confirms that the seed c axis is normal
to the crucible opening (the pulling-axis line), so the horizontal section is
the a–a plane. The original software designer confirmed that a recipe width is
the equivalent-area diameter. The plan and measured shape use A = πD²/4 in
both directions. Neither the length of a diagonal nor the distance between
two flats is used. New trial records identify this convention in metadata
version 2. Earlier circular-v1 records retain their original metadata and
hashes, including a provisional description that has since been superseded.
The 55% default yield is an independent planning assumption.

The supplied example (197 g crystal and 143 g residue) gives 57.94% crystal among
recovered solids. Interpreting an initial approximately 400 g charge additionally
requires knowing whether it was raw CaCO3 + WO3 or already-calcined CaWO4: an
exactly stoichiometric 400 g raw mixture loses approximately 53.04 g as CO2 and
has approximately 346.96 g CaWO4 equivalent. These rounded experimental values
do not establish a new universal yield or a faceting correction.

## Starting without Terminal

On macOS, open **CZ Control.app**. It executes the `cz-control` Conda Python
directly through Finder, without a Terminal parent. Closing an unrelated
Terminal does not close this app. The older Desktop `.command` shortcut now
opens the same application rather than owning the Python process. Window close
and macOS Quit both ask for confirmation; force-quit or loss of power cannot
show a confirmation.

Rebuild the launcher after relocating this checkout or the Conda environment:
`python tools/create_mac_launcher.py --destination "/path/to/CZ Control.app"`.
The default build goes into this project's `launchers` directory. Launch errors
are written to `~/.config/cz-control/launcher.log`. This is a development launcher
using the installed environment, not a bundled Python distribution.

On Windows 11, follow the [lab setup guide](docs/windows-lab.md) to create a
separate testing shortcut. The following default command is for installations
where you want to create or replace **CZ Control.lnk** on the Desktop.

```powershell
python -m pip install -e .
python tools/create_windows_launcher.py
```

This creates **CZ Control.lnk** on the current Windows user's actual Desktop
(including a redirected Desktop), pointing to that environment's `pythonw.exe`.
It opens the GUI without an associated terminal. The shortcut explicitly uses
the shared transparent multi-resolution ICO; the window uses the same artwork
and a Windows application identity rather than relying on Python's default icon.
The `.pyw` bootstrap locates this transferred checkout and logs startup failures
to `~/.config/cz-control/launcher.log`. No Mac username or path is copied into
the shortcut. Recreate the shortcut if the project/environment is moved again.
Native shortcut/selection overlays can still be added by Windows; no opaque
background is baked into the supplied icon. Final rendering needs a Windows
visual check; the shortcut builder is not executed on macOS.

The supplied crystal image is included in `src/cz_control/gui/assets` with
matching ICNS, ICO and Tk PNG assets. The launcher builder copies the ICNS into
the macOS bundle; Windows uses the ICO for its window icon. The asset conversion
has already been done and does not require Pillow in the control environment.
macOS 26 may wrap a legacy bundle icon in a rounded tile even when its ICNS
contains transparency. Use `tools/create_mac_launcher.py --finder-custom-icon`
when installing to apply the original artwork as a custom Finder file icon.
This calls AppKit through macOS's built-in JavaScript bridge, does not launch
CZ Control or control Finder through UI automation, and does not alter artwork.

The Desktop `.app` is only a small launcher referencing this checkout and its
Conda Python. It does not contain a compiled copy of CZ Control, so source edits
take effect on the next launch without rebuilding. Moving the checkout or Conda
environment requires updating that launcher's paths. On Windows or another
computer, copy the source project, create a compatible Conda environment there
and run `python -m pip install -e .`, then `cz-control-gui`. No macOS application
bundle is needed. Recreate the environment for the target operating system;
the existing Mac Conda environment and `.app` are not portable to Windows.

## Materials preparation

The top **Material prep** workspace is an offline planning tool, independent of
Demo/Physical mode. It calculates precursor quantities without sending device
commands. Its compact three-column layout keeps Batch, Recipe/Dopant and Results
alongside one another, with Calculate and export actions in a persistent footer.
The workspace has no outer scrolling area. Input padding is reduced without
reducing font sizes; the recipe editors and results table use the available
height. Long custom recipes scroll within those widgets rather than increasing
the panel height. The full calculation report and assumptions open in a separate
resizable window, which also updates or clears when the current inputs change.

A prominent, centred reaction panel above the recipe editor and beside the
feed table shows the validated, balanced host reaction in large bold type with
chemical subscripts, for example **CaCO₃ + WO₃ → CaWO₄ + CO₂**. Hovering an
ingredient highlights it and all matching feed-table rows in solid teal with
white text; hovering a feed row highlights the matching ingredient in the equation.
The table's fixed-size detail area displays the highlighted ingredient's actual
calculated mass, and equation hover brings a matching off-screen row into view.
Raw formula keys are preserved, including isotope-labelled dopant rows. Edits
clear stale quantities and refresh the reaction preview after a short debounce.
Invalid/unbalanced recipes display a completion prompt instead of an old equation.
Dopant feed is shown separately, not presented as a fully balanced doped reaction.

The balance dial and translation ruler use larger bold number labels and a
mathematical minus sign. Balance dial labels omit overlapping neighbors at
compact sizes without changing tick spacing or measured values.

The default target basis is **Crucible fill (%)**, initially 70% of the 50 mm
crucible. The available capacities supplied by the group are **98.175 mL for
50 mm**, **50.265 mL for 40 mm**, and **33.67394626 mL for 35 mm**.
Selecting a crucible applies its default fill: 70% for 50/40 mm and 50% for
35 mm. Saved custom percentages are preserved when loading a recipe. A **?**
button explains capacities, solid-equivalent charge, yield and crystal geometry.
Selecting the diameter and percentage updates
a grey, read-only target volume: **68.7225 mL** and **35.1855 mL** for the
50/40 mm defaults, or **16.83697313 mL** for 35 mm at 50% (1 mL = 1 cm³). Direct mass and volume entry remain available through
Target basis. Fill must be in (0, 100], and fill × process factor cannot exceed
100%. The process factor is applied once after the percentage-derived target.
The report and saved recipe include crucible diameter and target percentage.
These are crystal-equivalent feed volumes using the entered crystal density;
actual hot-melt and loose-powder volumes can differ.

All workspaces share the palette and form styling in `gui/theme.py`, including
readonly dropdowns, tabs, table headings, and text-area borders/focus states.
New GUI work must follow `gui/AGENTS.md` and reuse those styles so default
Tk/Clam grey/beige backgrounds do not reappear.

There are 25 editable starting templates: CaWO4, CaMoO4, ZnWO4, CdWO4, PbWO4,
SrWO4, BaWO4, YAG, LuAG, YAP, YSO, LSO, BGO, LiNbO3, LiTaO3, SrTiO3, BaTiO3,
MgAl2O4, Al2O3, SiO2, CaF2, LiF, NaCl, Si and Ge. These are stoichiometric
templates, not validated furnace/growth procedures. CaWO4 retains the original
calculator's density of 6.06 g/cm³. Other templates leave density blank rather
than guessing: use a mass target, or enter an appropriate reference/measured
density for a volume target.

Choose **Custom recipe**, or edit a template, and enter:

- The target chemical formula; parentheses, fractional atom counts and explicit
  isotopes such as `Yb[171]2O3` are supported.
- A mass or volume target and process factor (`1.05` adds 5%).
- Reactants, one per line: `formula | coefficient | purity (%)`.
- Byproducts, one per line: `formula | coefficient`, such as `CO2 | 1`.

All coefficients are per **one target formula unit**. Fractions such as `1/2`
are accepted. Leave every coefficient blank/`auto`, or press **Balance reaction**,
to solve the elemental balances. Ambiguous routes, missing chemicals, negative
coefficients and unbalanced manual recipes are rejected. Explicit isotope
identities are conserved too. Gaseous reactants, if included, are reported as
stoichiometric quantities and require their own supply; they are not powders
to weigh. Purity correction assumes the unspecified impurity is inactive.

The **Dopant** tab accepts an explicit dopant element, its precursor formula,
the host element/site being replaced, the host precursor to reduce, site ppm,
an optional isotope, precursor purity and an empirical incorporation fraction.
Site ppm counts all atoms of the selected host element in the formula: YAG has
three Y sites per formula unit, for example. The dopant precursor need not be
M2O3. Mixed precursors that also supply other host cations require a fully
specified custom doped formula and balanced reaction.

The simple substitution model retains the original dilute-doping approximation.
It does not infer valences, charge compensation, distinct crystallographic sites,
or the changed volatile/oxygen balance after doping. For an exact explicitly
specified doped composition, enter that composition as the target formula and
include all precursors/byproducts in the host recipe, with Add dopant disabled.
Atom conservation alone does not establish reaction feasibility, segregation,
volatilisation, growth yield or suitable operating conditions.

**Save recipe / Load recipe** use versioned JSON to preserve the host recipe,
density, precursor purities, batch inputs and dopant settings. Loading a recipe
never starts a calculation or a device action. **Copy report / Save report**
include input units, host reaction, precursor quantities and assumptions.
Changing inputs clears the old results and disables report export until the
next successful calculation. The separate growth geometry planner is described below.

Atomic/isotope masses and formula parsing use
[periodictable](https://periodictable.readthedocs.io/en/latest/guide/formula_grammar.html),
now declared in both `pyproject.toml` and `environment.yml` (`>=2.1,<3`).
Python's standard-library rational arithmetic performs reaction balancing;
no additional solver dependency is needed.

## Growth geometry planning

**Growth control** now contains a persistent offline geometry planner. Its
recipe list initially contains only **Calcium tungstate · legacy profile**.
The packaged JSON in `src/cz_control/recipes/growth/cawo4.json` stores the
50 mm reference: neck Ø6 × 21 mm, body Ø25 × 54.6 mm, shoulder half-angle 20°,
pointed tail half-angle 35°, pulling 0.7 mm/h and rotation 10 rpm. The body length
uses recorded duration × pulling speed; the source note retains the conflicting
printed 54.8 mm. The 40 mm record supports 0.8 uniform linear scaling. The 35 mm
case is explicitly labelled as an extrapolation, not a recorded growth.

The charge-to-crystal yield is displayed in a grey read-only entry. **Change…**
opens a separate editor and requires confirmation before applying a new value.
Changing yield preserves target crystal weight and recalculates required charge.
Loading a plan with a different yield also requires confirmation.
The parameter accepts decimal fractions or expressions such as
the default **0.55 (55%)**, chosen from the group's experience. It applies to available CaWO4-equivalent
charge, not total precursor weights that include material released as CO2.
With density 6.06 g/cm³ and default fills, the three default predicted crystal
masses are approximately 229.052 g, 117.273 g and 56.118 g respectively.
This empirical yield does not guarantee a particular crystal shape. Existing
saved plans retain their explicit yield and still require confirmation when it
differs from the current planning value.

The weight slider is a full-width ruler in **grams** covering all three default
weights. Clickable crucible icons mark the 35 mm / 40 mm / 50 mm default
fill/yield predictions (56.12 / 117.27 / 229.05 g). An icon selects its crucible,
resets its default charge fill and selects that weight. The handle supports mouse
dragging and Left/Right (1 g), Home and End keys. The ruler range is global;
an oversized target for the selected crucible clears the preview and explains
the required fill rather than silently increasing capacity or changing yield.
The ruler endpoints are planning bounds, not validated equipment limits.

**Charge fill (%)** and the weight slider are synchronized views of the same
plan: editing either updates the other, along with charge, profile and stage
times. There is no independent GUI mass multiplier. For example,
40 mm at density 6.06 and yield 0.55 gives 117.273 g at 70% fill and
83.767 g at 50%. Old saved plans with a base fill and multiplier load at the
same weight, combining their product into the displayed fill. **Reset** restores
the selected crucible's default fill at the current yield.

Increasing target weight multiplies both equivalent charge and crystal mass at
fixed yield. The planner derives the necessary charge and effective fill.
For reference volume V0 and target mass m at density ρ, every radius and stage
length uses common scale `(m / (ρ × V0))^(1/3)`. Angles stay fixed; stage duration
is scaled length divided by the saved pulling speed. A fixed physical viewport
and dashed saved-reference outline make the size change visible during sliding.
The table shows stage diameters, length, duration, cumulative end time and mass.

**Reference shape** selects the exact geometric reference for the selected
crucible (all lengths/diameters multiplied by D/50). For 35 mm this means 0.7×
the saved 50 mm height and about 74.53 g, requiring about 66.41% fill at the
default yield. Per the chosen default, **35 mm still starts at 50% fill**, giving
56.12 g and about 0.637× height. Its dashed 0.7 outline remains a comparison,
not a prediction that the 50% charge produces that larger crystal. **Reset**
restores the selected crucible's default fill at the current yield. Only the settings column
scrolls if necessary on a short screen; the weight ruler stays visible.

**Use Material prep batch** explicitly imports a calculated matching batch and
counts its process factor once. Changes in the planner do not silently rewrite
that Material prep batch. **Save plan… / Load plan…** preserve a portable JSON
snapshot of the reference profile and planning inputs; loading validates inputs
and recomputes dimensions and timing rather than trusting stored results.
The **?** window is non-modal, so its explanation does not block the event pump.

This planner has no instrument access. Its Start regulation action launches
only the explicitly confirmed demo workflow described above. Predicted mass
excludes the existing seed, and timing excludes preparation/cooling and
melt-level/interface-motion corrections. Yield is an editable assumption,
not an experimental guarantee. Workspace navigation retains the same planning
widgets, form values, device workers and active processes.

## Development environment

Create the environment from the project root:

```shell
conda env create -f environment.yml
conda activate cz-control
```

The initial VISA backend is `pyvisa-py`, which supports development and many
serial, USB, and TCP/IP instruments without a vendor VISA installation. A
vendor runtime such as NI-VISA may still be required for particular hardware.

Check the available VISA backends and resources with:

```shell
pyvisa-info
python -c "import pyvisa; print(pyvisa.ResourceManager('@py').list_resources())"
```

## Balance diagnostic

The XPE balance is connected at `/dev/cu.usbserial-2110` using 9600 baud,
7 data bits, no parity, one stop bit, and CR+LF line endings. The working
CoolTerm profile has XON/XOFF flow control disabled.

Request one immediate reading:

```shell
cz-balance immediate
```

Monitor twenty readings at two samples per second:

```shell
cz-balance monitor --interval 0.5 --count 20
```

The `SI` command used by these diagnostics returns either a stable or dynamic
reading immediately. The `S` command, available through `cz-balance stable`,
waits for a stable value.

Tare the balance using the next stable gross weight:

```shell
cz-balance tare --confirm
```

The Python API returns a structured `TareResult`. GUI code should ask the
operator for confirmation and run this blocking hardware call outside the UI
thread.

## Rotation-controller diagnostic

The Maxon DES 50/5 servoamplifier is connected at
`/dev/cu.usbserial-2140` using 38400 baud, 8 data bits, no parity, one stop
bit, and no flow control. Start the temporary interactive interface with:

```shell
cz-rotation interactive
```

It connects without commanding movement. The `run RPM` and `ramp RPM`
commands require an explicit confirmation. `zero`, `disable`, Ctrl+C, and
normal exit request zero speed; `disable` and exit also disable the
controller. The default software limit is ±100 rpm and can be made more
restrictive for a test:

```shell
cz-rotation --max-speed 10 interactive
```

Test the interface without hardware first:

```shell
cz-rotation --simulate --max-speed 10 interactive
```

The driver is synchronous and thread-safe. Future GUI code should call it
from a dedicated device worker and pass immutable readings to the UI thread.

## Generator diagnostic

The TRUMPF TruHeat MF generator uses the binary five-byte TRUMPF Huettinger
protocol over RS-232 at 9600 baud, 8 data bits, no parity, and one stop bit.
Find the current port using only the documented setpoint-read request:

```shell
cz-generator discover
```

If a normal status read reports a protocol or checksum problem, print the raw
responses to the documented read-only requests:

```shell
cz-generator --port /dev/cu.usbserial-PORT probe
```

The probe opens a fresh connection for every query and sends no write,
generator-on, or switching command.

Read the current regulation mode, setpoint, actual power, status, and faults:

```shell
cz-generator --port /dev/cu.usbserial-PORT --setpoint-scale 4095 status
```

The status output reports both the selected regulation mode and the regulator
currently intervening; these can differ when a limit regulator is active. It
also labels the nominal setpoint with its selected meaning: UDC (voltage), IDC
(current), or PDC (power). To test a regulation-mode change,
first make sure the generator output is off and its nominal setpoint is zero,
then run:

```bash
cz-generator --port /dev/cu.usbserial-PORT --setpoint-scale 4095 set-mode PDC
```

The physical-device command requires an exact typed confirmation and then
rechecks that the generator reports OFF, switching and contactor are off, and
the nominal setpoint is exactly zero. It writes the mode once and verifies the
readback. It never sends Generator ON or switching-enable commands. A safe
simulator check is:

```bash
cz-generator --simulate set-mode UDC
```

The setpoint scale must match the value selected in the generator's RS-232
front-panel menu: 1000, 4095, or 10000. Percentage actual values must also be
selected there. A completely simulated one-second ramp from 0% to 1% is:

```shell
cz-generator --simulate --setpoint-scale 4095 ramp 1 3600 --max-power 2 --interval 0.2
```

For a physical setpoint-only test, keep generator output off and specify an
explicit maximum. The slope is in percentage points per hour:

```shell
cz-generator --port /dev/cu.usbserial-PORT --setpoint-scale 4095 \
  ramp 1 60 --max-power 2 --interval 5
```

The physical command prints the current and target values and requires a
target-specific typed confirmation. The library verifies PDC regulation,
quantizes every setpoint to the selected front-panel scale, reads back every
write, and stops sending updates on communication failure. Regulation-mode
changes use the separate guarded command above. The CLI remains a setpoint-only
tool. The GUI's explicit output controls use the separate guarded library
`enable_output()` and `disable_output()` methods. The GUI also supports an operator-confirmed reset for fault 51950.

### Explicit generator output and fault monitoring

In Manual setup, **Enable output…** requires confirmation, unlocked physical
controls, UDC mode, RS232 control, no reported generator fault and a **zero actual
setpoint readback**. Enter the generator's operating menu on its panel first,
and verify **Setpoint [RS232]** there as well as the RS232 control selection;
the manual treats control source and setpoint source as separate settings.
Enable explicitly selects UDC only at OFF/zero; it does not change remote mode or reset an error. It blocks
switching (`0x50=0`), generates an OFF→ON edge (`0x4F=0`, then `1`), verifies ON,
and explicitly releases switching (`0x50=1`). It checks faults, zero setpoint and
mode again before release. An uncertain ON/release acknowledgement is never
retried automatically; the driver attempts block/OFF and reports any uncertainty.
These commands follow the supplied TRUMPF manual, table 8.7 and pp. 137/144.

After enabling at zero, enter **Target power indicator (%)** and **Slope %/h**, then
confirm **Start ramp**. The three main values are **Working power** (ramped request),
**Actual power** (latest U% × I% / 100), and **Target** (final request).
UDC request, measured voltage/current and separate PDC readback
are shown underneath. The RS232 scale still matches the generator panel internally;
it does not define the input unit. **Hold** freezes the power request while UDC
feedback continues. **Output OFF** takes the priority path, cancels both ramp and
feedback, attempts block/OFF, verifies the result and clears the UDC setpoint.
Closing/disconnecting an unlocked session also attempts output OFF; a read-only
session never sends output commands. A failed OFF must be checked at the panel.

The existing session worker checks faults before advancing each ramp, across all
workspaces. Faults, lost feedback or unexpected output loss cancel the ramp and
latch a review requirement. On an unlocked connection it attempts block/OFF
once; monitoring and recording continue. The GUI now shows the full function /
fault code (for example **51950**), and records the interlock reason. Link recovery
or fault clearance leaves the generator under operator control. For a single
51950, verify cooling in the power-supply branch and resolve the cause.
Use **Output OFF** if needed to block switching and zero the stored setpoint,
then select **Tools → Review cooling fault 51950…**. Compare the fault with
the panel before confirming. The device reset clears all pending faults.
Each confirmation permits one reset attempt for that trip. Check the panel if
the reset outcome is uncertain. After clearance, **Enable output…** at zero
and **Start ramp** are separate operator actions. This procedure has been
tested with a simulated generator and an emulated serial link.

**Automatic recovery from 51950 (added 2026-12-15).** The persons in charge
verified that resetting fault 51950 and restarting poses no risk and approved doing
it automatically. On an unlocked session where this program had output on, and
51950 is the only pending fault, the generator worker records the trip as before
and then, without a prompt: confirms block/OFF and a zero UDC request, sends one
guarded fault reset, confirms the fault is gone, runs the normal zero-setpoint
enable, and then restores the session's request as it was just before the trip:
the working power, target and slope, and the last UDC voltage request, which is
written back in one step (never above the configured voltage ceiling) so
heating resumes at once. The ramp continues from where it stopped; it does not
skip ahead by the time lost. If that one write fails, output stays ON and the
feedback loop raises the voltage instead. The generator checks its water flow when it receives a
reset and keeps the fault while flow is too low, so a reset that clears marks a
false alarm. If the fault is still reported, the attempt repeats every 2 s, up
to 15 attempts (about 28 s). The first success ends the retries. After 15
failures the program stops sending commands, leaves output OFF, shows "Check
the cooling water" and waits for the fault to be cleared and for **Enable
output…**; it does not restart on its own later. **Output OFF** cancels a
recovery in progress. If output was not on under this session, the fault is
reset (same 15-attempt limit) and output stays OFF. Any other
fault code, more than one pending fault, lost feedback, an unexpected stop without
the code, and read-only sessions behave as before, and the reviewed reset in the
Tools menu remains available. Each recovery is written to the session log and to
the recorded generator readings (`recovery_count`, `recovery_note`). Eligible codes
are `AUTO_RECOVERY_FAULTS` in `src/cz_control/gui/udc_runtime.py`; an empty set
switches the feature off. The attempt count and spacing are the
`recovery_attempts` and `recovery_retry_seconds` arguments of
`UdcGeneratorRuntime`. The rule itself is in
`src/cz_control/gui/fault_recovery.py`, separate from the device commands.

**Error treatment → Reset generator fault… (added 2026-12-16).** Under RS232
remote control the reset key on the generator panel does not act, so a fault that
automatic recovery gave up on, and any fault it never resets, could not be
cleared. This menu command is the operator's reset. It shows the pending fault,
asks for confirmation and sends one reset; it can be repeated as often as needed.
It is available for any fault code and any number of pending faults, and the
reset clears all of them if the generator accepts it. It requires unlocked
controls, RS232 control, fresh feedback and output already OFF; the zero request
is confirmed first. It never switches output on: afterwards **Enable output…**
and **Start ramp** remain separate operator actions. Tested with the simulated generator and an emulated
serial link only, not on the physical generator.

## Translation-axis diagnostic

The Schneider Electric Lexium MDrive translation axis uses the conversion
recovered from the original LabVIEW program: 51,200 microsteps per motor
revolution, 10 motor revolutions per millimetre, and therefore 512,000
microsteps per millimetre. Growth mode is limited to 1 mm/h and setup mode is
limited to 120 mm/min. The furnace-facing coordinate convention is positive
up and negative down. The installed controller's native counter has the
opposite sign; the physical driver inverts both commands and feedback so this
detail does not leak into GUI or experiment code.

An RJ45 cable does not by itself prove that the electrical protocol is
Ethernet. For a direct network connection, use the controller IP with the
standard MCode/TCP port 503:

```shell
cz-translation --host CONTROLLER_IP interactive
```

If the RJ45 cable goes through an RS-422/485-to-USB converter, list serial
ports and select the appropriate one:

```shell
cz-translation ports
cz-translation --serial /dev/cu.usbserial-PORT --baud 9600 interactive
```

Exercise all safety and conversion logic without hardware first:

```shell
cz-translation --simulate interactive
```

The test interface is read-only on startup. A bounded jog requires an explicit
profile arm, a second `MOVE` confirmation, and automatically stops and disarms
after the specified number of seconds. Absolute positioning remains locked in
the Python API until both software travel limits are configured. A guarded
absolute-position test, using 100 mm/min by default, can be enabled with known
safe limits:

```shell
cz-translation --host 192.168.33.1 --min-position SAFE_MIN --max-position SAFE_MAX interactive
```

Inside the diagnostic, use `arm setup` followed by `move TARGET_MM [SPEED]`.
Before confirmation, the diagnostic displays the requested and exactly
quantized controller position and velocity.
