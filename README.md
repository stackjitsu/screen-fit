# screen-fit

Portable, **one-shot native KDE custom tiles** for a measured damaged 1920×1080
panel. KWin owns the layout and saves it across login/reboot. There is no daemon,
autostart entry, geometry watcher, or automatic window-selection code.

## Quickstart after a distro hop

Use a KDE **Wayland** session with Plasma/KWin **6.6 or newer in the 6.x series**.
The source baseline is 6.6; read-only live API verification was performed on
6.7.3. Later 6.x releases must also pass the runtime capability checks. Plasma
6.5 and older are rejected because padding was persisted globally there.

```bash
git clone https://github.com/stackjitsu/screen-fit.git
cd screen-fit
python3 native_layout.py apply --output eDP-1
python3 native_layout.py status --output eDP-1
python3 native_layout.py restore --output eDP-1
```

This is a **private GitHub repository**: cloning requires an authenticated
GitHub account with access. After reinstalling, you can optionally use GitHub
CLI to authenticate and clone:

```bash
gh auth login
gh repo clone stackjitsu/screen-fit
```

`gh` is optional for cloning and is not a native-layout runtime dependency.
Keep credentials out of repository files. Commands run relative to any clone
location. No private
`fits.json`, monitor UUID, captured window identity, or old home-directory path
is needed to apply the checked-in profile.

Before applying, you can run the complete read-only preflight:

```bash
python3 native_layout.py apply --dry-run --output eDP-1
```

`--output` selects a **live connector name**, which may differ after reinstalling.
It can be omitted only when exactly one connected, enabled output exists. With
multiple active outputs, the command lists their names and requests a selector.
Only the selected output's custom trees are changed, on **all existing virtual
desktops**. New desktops can start with KWin's default 25/50/25 layout: **rerun
apply after adding desktops**. They are not promised automatic inheritance.

### Dependencies

Use distro **system Python 3**, with `dbus-python` and PyGObject/GLib, plus
`kscreen-doctor`, `kreadconfig6`, and `kwriteconfig6`. The commands report missing
dependencies; they never install packages or invoke sudo.

Typical distro package names (install through your normal package manager):

| Distro | Required packages, in addition to KDE Plasma/KWin 6.6+ |
| --- | --- |
| Arch | `python`, `python-dbus`, `python-gobject`, `kscreen`, `kconfig` |
| Debian/Ubuntu | `python3`, `python3-dbus`, `python3-gi`, `gir1.2-glib-2.0`, `kscreen`, `libkf6config-bin` |
| Fedora | `python3`, `python3-dbus`, `python3-gobject`, `kscreen`, `kf6-kconfig` |

Older distro releases may ship an unsupported Plasma version or only Qt5 tools;
check that the **6-suffixed KConfig binaries** above are available. `qdbus6` and
PySide6 are not required by the native-layout command. PySide6 is optional, only
for the calibration GUI (`pyside6` on Arch, `python3-pyside6.qtwidgets` on
Debian/Ubuntu, `python3-pyside6` on Fedora; package names vary by release).

## Using the layout

- Hold **Shift while dragging a window** to enter KWin's custom tiles.
- **Meta+T** opens the native tile editor (default KDE shortcut).
- Ordinary edge snapping and ordinary quick-tile shortcuts retain KDE's normal
  half/corner geometry; they do **not** choose these custom tiles.
- Application minimum widths, frame decorations, and native KWin constraints
  still apply. Some applications cannot fit the 480-logical-pixel right tile.
- Rebuilding a native tree can resize/retile windows already attached to that
  tree. Restore restores the layout and plugin settings, not old window frames.

## Portable profile

[`profiles/damaged-1080p.json`](profiles/damaged-1080p.json) contains only the
reference logical size/scale/normal transform and normalized floating geometry:

| Tile | x | y | width | height | Reference logical rectangle |
| --- | --- | --- | --- | --- | --- |
| Left | 0 | 0 | 0.5 | 1 | `(0, 0, 960, 1080)` |
| Right | 0.75 | 0 | 0.25 | 1 | `(1440, 0, 480, 1080)` |

**Padding is zero. There is no middle tile.** The interval `x=0.5…0.75` is left
out. Native relative coordinates also work when the output has a nonzero or
negative origin in a multi-monitor arrangement.

Apply requires live logical **1920×1080, scale 1, normal transform**. It checks
actual KScreen metadata against KWin's live output geometry and rejects a
mismatch: recalibrate and deliberately edit the profile instead of silently
scaling the physical-damage measurements. `--profile path/to/profile.json` can
select another schema-1 two-tile profile. Native tiles use the output's work
area; apply also rejects a reduced area from reserved panels/struts. Enable
panel auto-hide if you want the measured full-height rectangles.

Measurement cannot determine physical flashing or whether a patch is safe;
the profile records the user's visually checked geometry.

## Persistence and restore

Apply preflights the public tile API and snapshots the entire selected tree,
including nested layouts and padding, **before any mutation**. A uniquely named
temporary script runs once and reports its result to a temporary Python D-Bus
service. KWin's `split()`, `remove()`, `relativeGeometry`, `layoutDirection`, and
`padding` interfaces build the native trees. The helper waits beyond KWin's
2000ms save debounce and verifies saved settings using `kreadconfig6`, then
unloads only its unique script. It never writes native `[Tiling]` entries itself
or starts all scripts/reconfigures KWin.

Apply disables only `screen-fit-right` and `krohnkite` enabled keys, using
`kwriteconfig6`, and unloads those specific runtime scripts. Other plugins are
preserved. A remaining legacy login entry blocks apply until you run
`python3 snap.py disable`; the currently disabled legacy handler has no such
entry. The native helper creates no login entry.

Durable originals and prior plugin key/runtime states live in
`$XDG_STATE_HOME/screen-fit/native-backup.json`, defaulting to
`~/.local/state/screen-fit/native-backup.json`. Owner-only raw `kwinrc` recovery
copies live there too. Moving/deleting the clone does not delete the backups;
run restore from another clone on the same machine. Repeated apply preserves
the first original and adds originals for newly encountered desktops.

Restore rebuilds only backed-up desktops on the selected live display. Removed
desktops are skipped; new unmodified desktops and other outputs are preserved.
Prior plugin settings/runtime loading are restored after the last managed
output is restored, including declarative Krohnkite packages. Unrelated KDE
configuration is never replaced with the raw config backup. If a layout or an
owned plugin setting has been edited since apply, restore reports the conflict
and retains the original snapshot rather than overwriting that edit. Failed or
interrupted mutations retain recovery state; inspect `status` and run `restore`.
Recovery claims use only per-desktop completed/partial snapshots reported
synchronously by the helper's own mutation. Preflight rejection does not claim
an unrelated user edit. Original per-node padding overrides are restored after
the recursive root-padding autosave pulse; KWin persists only root padding, so
nonuniform overrides are preserved in the live restored tree, not across login.

KWin's current local `kwinoutputconfig.json` supplies the selected connector's
UUID solely for persisted-settings verification and restore identity checks.
It is not a portable placement selector. Ambiguous/missing local mappings abort
with a request to save KDE Display Configuration first.

## Calibration and retained legacy code

These utilities remain available; private measurements/backups are ignored by
Git:

```bash
QT_QPA_PLATFORM=wayland python3 calibrate.py
python3 measure.py list --json
python3 measure.py capture left --window SELECTED_UUID --note "Visually checked"
python3 measure.py capture right --window SELECTED_UUID --note "Visually checked"
python3 measure.py fits
```

The optional calibrator measures its own dedicated window. Explicit capture
saves logical KWin frame geometry and live output metadata to local `fits.json`.
Neither utility moves other windows or changes the native tile layout. The old
`snap.py`, `snap_test.py`, `kwin/contents/`, diagnostics, and legacy tests remain
as **experimental disabled event-snap code**, not the native quickstart path.
The retained read-only diagnostic is an inert template requiring an explicit
calibration identity in a temporary rendered copy. Machine-specific live
receipts are local, ignored artifacts; portable source has no captured IDs.

## Development

See [AGENTS.md](AGENTS.md) for the architecture map and contribution workflow.

## Tests (no live layout mutation)

```bash
python3 -B -m unittest test_native_layout -v
node --test test_native_layout.js
QT_QPA_PLATFORM=offscreen python3 -B -m unittest discover -p 'test_*.py' -v
node --test test_native_layout.js test_snap.js
```

The native tests execute the actual one-shot JavaScript against a semantics-aware
mock of KWin's public API, including nested/empty restoration, idempotency,
desktop/output scope, unsupported/read-only APIs, and stale preflight rejection.
Python tests use temporary configuration/state and check profile validation,
persisted serialization, plugin recovery/conflicts, failure recovery, and
read-only status/dry-run. Tests use synthetic identities and standard temporary
directories, without private fits or harness paths. Node is a test-only
dependency; optional PySide6 GUI tests are skipped when PySide6 is absent.

Source references: KWin [6.7.3 tile.h](https://raw.githubusercontent.com/KDE/kwin/v6.7.3/src/tiles/tile.h),
[customtile.h](https://raw.githubusercontent.com/KDE/kwin/v6.7.3/src/tiles/customtile.h),
[customtile.cpp](https://raw.githubusercontent.com/KDE/kwin/v6.7.3/src/tiles/customtile.cpp),
[workspace_wrapper.h](https://raw.githubusercontent.com/KDE/kwin/v6.7.3/src/scripting/workspace_wrapper.h),
[tilemanager.cpp](https://raw.githubusercontent.com/KDE/kwin/v6.7.3/src/tiles/tilemanager.cpp),
and the [6.6 persistence baseline](https://raw.githubusercontent.com/KDE/kwin/v6.6.0/src/tiles/tilemanager.cpp).
