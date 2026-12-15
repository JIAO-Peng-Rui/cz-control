# Application continuity

Workspace navigation must always be independent of instrument sessions and
process control. Switching views may only change visibility and presentation;
it must not pause, stop, reset, reconnect or recreate active device workers,
controllers, ramps, seed insertion, telemetry, recording or their time bases.
Safety monitoring and data collection continue in every workspace. Preserve
panel inputs and collected history. Keep instrument I/O and long calculations
off the GUI thread. New controllers and recording services belong to the
session/application runtime, never to a panel's show/hide lifecycle.

Retain explicit Stop, shutdown, connection changes and actual safety interlocks.
Include regression tests for continuity whenever navigation or runtime
ownership changes. Follow the shared styling rules in `src/cz_control/gui/AGENTS.md`.

Device workers publish once to `SessionBackend`. Views and future controllers
must reuse its readings, acquisition timestamps and bounded histories rather
than sample devices themselves. Keep durable recording independent of GUI
event consumption; historical database queries belong on background threads.
Treat recording faults and stale/invalid measurements explicitly in future
control policies. Never grow in-memory histories or queues with run duration.
