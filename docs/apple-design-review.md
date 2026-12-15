# CZ apple design — design study

## Scope and verdict

A separate, removable Tk desktop edition for a furnace operator who needs to
understand readings, prepare a crystal-growth plan and move between workspaces
without interrupting the process. Rating: **Good as a visual preview**. This is
Apple-guided presentation in the existing cross-platform toolkit, rather than a
native AppKit rewrite. The recognisable element remains the teal crystal profile
and its connection to mass and stage timing.

This repository contains the Apple design edition. The original CZ Control
folder remains separate. The original workstation keeps the hashes of the
149 copied files in its local `BASELINE_MANIFEST.json`.

## Design decisions

- One persistent sidebar for Manual setup, Growth control and Material prep;
  the redundant horizontal workspace bar is removed. Command+1/2/3 (Control on
  Windows) and View menu commands provide the same navigation. On shorter displays navigation moves into the header; the startup layout is fixed.
- A compact header keeps simulation/physical mode, connections, recording status,
  recording warnings and the active-demo lock visible above the content.
- White work areas on a quiet grey background; teal primary actions; labelled
  fault/stop states. Rounded ttk buttons retain normal commands, keyboard focus,
  hover and press/release behaviour, including hold-to-move controls.
- Real font roles now work: the old global Tk font option was overriding ttk
  headings and metrics. Body 13 pt, supporting text 12 pt, inputs 14 pt, section
  labels 15 pt bold, headings 21 pt bold, main numeric readings 23 pt bold.
  The reaction equation is 20 pt bold to fit a narrower pane.
- The window uses screen dimensions and the window manager's limits at startup. The Windows taskbar allowance reduces client height without changing the chosen width or workspace navigation. Edge resizing and maximise are disabled after the window reaches its requested size.
- Manual setup keeps both instrument rows together by using less vertical padding on Windows and placing the log below the trend when needed. The log spans the full width when space permits. Power & balance / Motion tabs are reserved for displays where both rows cannot fit. The workstation check verifies that controls are visible after switching workspaces.
- Motion: no added decorative animation, blur or transparency.

### Palette and measured contrast

Ratios below use the WCAG relative-luminance formula and exact source hex values,
not colours estimated from screenshots. They are text-on-white ratios.

| Role | Value | Contrast |
| --- | --- | --- |
| Background / content surface | #F3F5F7 / #FFFFFF | — |
| Main text | #1D2935 | 14.78:1 |
| Supporting text | #566573 | 5.99:1 |
| Teal action / actual-value identity | #006D66 | 6.21:1 |
| Blue setpoint / focus identity | #245CBA | 6.34:1 |
| Fault signal | #B4233B | 6.47:1 |

Supporting text on disabled fill #E7EBEE is 5.00:1. State words such as LIVE,
OFF, FAULT and Stable accompany colour. Existing safety meanings are retained.
Light appearance is deliberately retained under the project's shared GUI rules;
dark appearance and automatic system accessibility colour variants are deferred.

### Layout plan

Regular window, about 1480 × 960 logical pixels:

```text
┌──────────────┬─────────────────────────────────────────────────────┐
│ CZ / station │ Workspace title     Mode · Connections · Recording │
│              ├─────────────┬───────────────────┬───────────────────┤
│ Manual setup │ Live trend  │ Generator         │ Balance           │
│ Growth       │             ├───────────────────┼───────────────────┤
│ Materials    │             │ Translation       │ Rotation          │
│              ├─────────────┴───────────────────┴───────────────────┤
│              │ Session log                                         │
└──────────────┴─────────────────────────────────────────────────────┘
```

Compact window, selected for the usable display area:

```text
┌──────────────┬────────────────────────────────────┐
│ Sidebar      │ Title / session status             │
│ (can hide)   ├─────────────┬──────────────────────┤
│              │ Live trend  │ Generator            │
│              │             │ Balance              │
│              │             │ Translation / Rotation│
│              │             │ ↕ scroll             │
│              ├─────────────┴──────────────────────┤
│              │ Session log                        │
└──────────────┴────────────────────────────────────┘
Growth: Charge / Start tabs beside Profile / Stage table tabs.
Materials: compact equation and existing Recipe / Dopant tabs.
```

### Critique

The layout follows instrument preparation and scientific planning rather than a
consumer dashboard template. Keeping the crystal geometry, unambiguous units,
separate actual/setpoint values and visible session status matters more than
adding decoration. The old horizontal workspace selector was removed because it
duplicated the new sidebar. A trade-off remains: short displays use tabs, so not every detail is visible simultaneously. All fields and scientific content remain accessible without page scrolling.

## Operation, isolation and removal

Open `CZ apple design.app` on this Mac, or run `python launch.py` with the
existing cz-control environment. `launch.py` explicitly imports this folder's
source, avoiding the original environment's editable package installation.
The launcher resolves its project relative to its own location. Its Python
interpreter path is specific to this Mac; this is not a distributable Windows
executable. No dependencies were installed or changed.

Automatic settings, session recordings and launcher logs
belong to `local-data/` inside this folder. Saved connection addresses and
translation safety settings were initially copied, not linked, from the existing
configuration. Preview startup uses simulation and does not automatically probe
instruments. Connecting physical instruments remains an explicit existing action.
Never have both editions controlling the same instruments simultaneously.
User-selected file exports may go wherever the operator chooses.

To remove: quit this edition, export any wanted preview data, then move this
whole folder to Trash. The original source and its configuration are independent.
If this design is preferred, merge only the reviewed presentation changes into
the current main project; do not overwrite newer device/control work with this
snapshot. Edition paths/identity and launcher are isolation measures, not changes
to the main application's desired data location.

## Verification and limits

- 714 tests passed using this copy's `src` directory, including added coverage of
  the actual Apple dashboard's navigation, continued ramp/Step
  timing and heartbeats, background polling, shared history and durable recording.
- Original copied files all matched their baseline hashes after the design work.
- Generator, balance, rotation and translation protocol/runtime logic is unchanged.
  The translation safety module changes only its default configuration directory.
  Session runtime ownership, output interlocks, explicit Stop and shutdown remain
  the existing implementations. Physical growth control is still unimplemented.
- Visually inspected the running Mac simulation, all three workspaces and compact
  window behaviour. No physical instruments were exercised.
- Windows appearance, screen-reader support, automatic text-size scaling and
  system high-contrast variants are not verified. Tk controls/canvas drawings
  cannot be claimed to provide native AppKit or full VoiceOver integration.
- Light-only appearance is an intentional project constraint. No Liquid Glass
  imitation or translucent content has been added.

## Design references used

References are the installed Apple Design skill's local HIG pages. Quotes are
short design rules; implementation choices above are our judgment for Tk.

- `layout.md › Visual hierarchy`: “Align elements to make them easier to scan”.
  Aligned readouts, related controls and a separate navigation column implement
  the principle without changing scientific content.
- `typography.md › Ensuring legibility`: “Use font sizes that most people can
  read easily.” Its macOS table gives 13 pt default / 10 pt minimum; our ordinary
  body stays at 13 pt and supporting text at 12 pt.
- `sidebars.md › Desktop (macOS)`: “Avoid putting critical information or actions
  at the bottom of a sidebar.” Only shortcut hints appear there.
- `color.md › Inclusive color`: “Avoid relying solely on color to differentiate”.
  Existing explicit state labels accompany lamps and coloured actions.

Also reviewed accessibility, macOS design, buttons, charting data, cross-platform
translation and source-audit references before implementing the preview.

## Fixed-window update — 7 December 2026

The first size-lock attempt froze Tk's 200×200 macOS placeholder. Regression
coverage now requires the selected size to be realised before locking. The
full display is 1728×1117 logical pixels, while the usable window-manager height
is 993; the final window is 1600×969. A simulated 1366×768 display selected
1224×680 and was inspected without page scrollbars. Windows visual verification
remains outstanding.

Removed the intermediate canvas/scrollbar workspace containers and retained a
fixed presentation host with panels constructed once. Button map handlers now
skip unchanged styles. In a 15-switch Mac simulation layout benchmark, callbacks
to the next idle event measured about 2 ms, with a maximum below 3 ms. This
measures GUI callback/geometry work, not end-to-end display refresh latency,
and does not establish a numeric speed-up over the previous edition.

## Cross-platform refinement — 15 December 2026

Scope: presentation only, for the same fixed window on macOS and Windows. The
startup geometry in `window_layout.py` is unchanged. No device, session, ramp
or recording code was touched.

Why Windows differs: Tk font sizes are points. One point is one pixel on a Mac
and about 1.33 pixels at Windows' standard 96 DPI, while widths written in
pixels stay the same. Text therefore outgrows fixed-pixel regions on Windows.
The fixes below measure text instead of assuming one platform's metrics.

| Finding | Severity | Change | Reference |
| --- | --- | --- | --- |
| The Material prep subtitle wrapped at 290 px, so the header grew by about 11 px and the whole workspace jumped when switching to it | High | Subtitle stays on one line; content starts at the same height in all three workspaces | `layout.md › Visual hierarchy` |
| Stage table cut off "Affinage / neck", "Tête / shoulder" and two headings at Windows text sizes | High | The unchanged 610 px table request is shared by measured text width | `typography.md › Supporting Dynamic Type`: "Keep text truncation to a minimum" |
| Sidebar title and notes wrapped onto extra lines at Windows text sizes | Medium | Sidebar labels are fitted to the fixed 152 px text width, never below 10 pt | `typography.md › Ensuring legibility` (macOS minimum 10 pt) |
| Editable field outline was 1.31:1 on white | Medium | New `FIELD_BORDER` #87939F, 3.13:1; locked fields keep the quiet #DCE2E7 | Judgment, from WCAG 1.4.11; `color.md › Best practices` on varied lighting |
| Text fields showed Clam's default blue-grey focus outline while dropdowns used teal | Medium | Both use a two-pixel teal outline | `accessibility.md › Speech`: "Let people use the keyboard alone" |
| The speed state (FAST, MODERATE, SLOW) was a solid red, amber or green pill, the same look as Stop and Output OFF | Medium | Pale tint with coloured text and outline; solid fills are reserved for buttons. Text on tint is 4.58:1 to 5.33:1 | `color.md › Best practices`: "Avoid using the same color to mean different things" |
| Status lamp sat about 100 px from its state word | Medium | The word starts at the lamp | `layout.md › Visual hierarchy`: "Group related items" |
| Three title styles for sibling panels: 21 pt chart title, 15 pt card titles, 13 pt regular log title | Medium | All use the 15 pt bold section role | `typography.md › Conveying hierarchy` |
| Sidebar rows were centred | Low | Rows share one leading edge; the compact header row stays centred | `layout.md › Visual hierarchy`: "Align elements to make them easier to scan" |
| Session log broke lines in the middle of words | Low | Word wrapping | Judgment |
| Tk's own message-box buttons raised an error in the button style handler on X11 | Low | Handler ignores widgets Tk built itself | — |

Verification: the simulated app was rendered on a virtual display at macOS
point scaling (1728×1117 and 1440×900) and at Windows 96 DPI scaling through
the app's Windows layout branches (1920×1080 and 1366×768), before and after.
Substitute fonts with similar or wider metrics were used, so this checks layout
and fit, not exact glyph rendering. Neither a real Mac nor a real Windows
display was inspected for this update.

Not changed, for a later decision:

- **System typeface on the Mac.** The interface uses Helvetica Neue; the
  platform typeface is San Francisco (`typography.md › Using system fonts`).
  Switching changes text widths in a fixed window and needs a look on the Mac.
- **Text size on Windows.** Body text is 13 pt on both systems, which is 17 px
  on Windows against 13 px on a Mac. Matching the Mac's proportions would mean
  about 10 pt on Windows. This is a readability decision for the lab PC.
- **Menu bar.** There is no Edit, Window or Help menu
  (`the-menu-bar.md › Edit menu`, `› Window menu`, `› Help menu`).
- **Edition wording.** The sidebar still says "Apple design edition" and
  "Independent preview"; the Material prep title appears twice on its page.
- Dark appearance remains deferred under the project's light-theme rule.
