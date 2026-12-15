# GUI design conventions

Maintain the existing light theme in every workspace and dialog. Use the palette
and form styles in `theme.py` and font roles in `typography.py`; extend these
shared modules when adding a widget family instead of defining a separate theme.

Dropdowns, notebook tabs, table headers and text areas must match the surrounding
white/pale-blue surfaces. Define readonly, disabled, selected, hover and focus
colours explicitly so the underlying Tk/Clam grey/beige defaults do not appear.
Use `text_options()` for Tk Text borders, background and focus styling. Readonly
numeric entries use the existing grey `Locked.TEntry` style. Preserve readable
font sizes and stable container geometry when values or selections change.

Tk font sizes are points: one pixel each on macOS, about 1.33 at Windows'
standard 96 DPI, while pixel widths do not scale. Where text must fit a fixed
pixel region, measure it with `text_width()` or `fitted_font()` from
`typography.py` instead of assuming one platform. Editable fields use
`FIELD_BORDER`; status pills use `tint()` with coloured text, and solid fills
are reserved for buttons. Keep the contrast checks in
`tests/gui/test_design_tokens.py` passing when changing the palette.

# Continuous operation across workspaces

Workspace selection is a view-only operation. Keep panels alive and show/hide
them; never start, stop, reconnect or recreate instrument workers, controllers,
ramps, Step sequences, telemetry queues, time bases or recording sessions when
a workspace is selected or hidden. Monitoring, command processing, safety
checks and data collection must continue independently of the visible panel.
Preserve form inputs and history when navigating. Keep blocking instrument I/O
and long computations off Tk's thread. Future growth controllers and durable
recording belong to the application/session runtime, not workspace lifecycles.
Add regression coverage when extending workspace navigation or runtime ownership.
Explicit Stop, disconnection, shutdown and real safety faults retain their
normal behavior; navigation must neither bypass nor trigger those actions.

Use the session's `SessionBackend` for shared readings and bounded history.
Publish acquisition events once from device workers; never duplicate sampling
for a panel. Disk recording must continue without the GUI consuming events.
Run historical database queries off Tk and limit returned plot points. Preserve
acquisition timestamps and explicit recording/measurement health for future
controllers. Do not introduce unbounded queues, histories or plot data.

Growth playback is explicitly demo-only. Physical regulation must stay disabled
until a separately reviewed controller is implemented. Never let a presentation
widget fabricate physical measurements or send growth commands. Demo projection
is session-owned and must reject physical mode. Keep demo telemetry temporary;
retain physical recordings. Manual editing and command submission stay locked
for an active demo, including Manual setup Stop/Hold. The operator stops playback
only from Growth control. Backend hardware interlocks and shutdown remain active.
Stage calendars and profile/plot navigation are presentation-only.
The mass regression plot uses an explicitly applied lookback in seconds and
always follows the present. Keep mouse zoom/pan disabled for this plot; preserve
overview navigation. The displayed fit and vertical range follow visible samples
without changing backend estimation or control settings.
Overview +/− changes the integer Last X h preset (minimum 1); it does not perform
geometric zoom. Draw reference dashes above profile fills. Keep the live readouts
in the upper half of their card and reserve the lower half for controller inputs.
Back to plan is demo-only. Trial starts require a name; demo data remains temporary.
Named trial recording and reviewed reference calibration are session-owned,
append-only operations. Trial journal writes must be acknowledged after durable
commit before being shown as successful. Keep historical review and database
writes off Tk. Require fresh validated measurements at Apply, retain original
baselines and stopped-period data, and check calibrated physical travel.
Import/recalibration never starts regulation or restores outputs. Physical
growth control remains disabled pending separate implementation and review.
Calibration profile alignment keeps the frozen proposed shape unchanged and
only translates the mass-derived outline vertically. Never change inferred
widths or motor coordinates to manufacture a match. Reconstruct raw logs off
Tk with bounded memory, preserve gaps/stopped periods, and verify the reviewed
source prefix before committing. Logged reference changes, reverse motion and
equipment faults disqualify GUI alignment; offer a fresh attempt. Constant
width cannot uniquely identify recipe height. An alignment never starts PID.
Calibration monitoring is always live, including during history queries and
commit waits. A stopped regulator does not imply a stopped physical process.
Keep mass-equivalent progress explicitly separate from measured pull height;
optional model-follow selection must retain its anchor/provenance and use the
fresh Apply mass. Calibration's manual power card must reuse the existing
generator worker, require explicit target/slope confirmation and unlocked
controls, and recheck power ownership at execution. Never auto-enable output,
switch regulation/remote mode, or reopen the serial port for a dialog. Hold
retains the priority path; window navigation/close does not cancel a ramp.
