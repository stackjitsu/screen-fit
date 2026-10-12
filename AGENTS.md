# Working on screen-fit

## Architecture and invariants

- `native_layout.py` owns the CLI, preflight, D-Bus orchestration, persistence
  verification, and recovery-state ownership.
- `kwin/native-layout.js` performs one-shot public native tile-tree operations,
  scoped to the selected display and requested desktop targets.
- `profiles/` is the portable source of truth; start with
  `profiles/damaged-1080p.json` when changing layout intent.
- `measure.py` and `calibrate.py` are optional measurement helpers.
- `snap.py`, `snap_test.py`, and `kwin/contents/` are disabled experimental
  legacy event-snap code; use the native path for current layout work.
- KWin owns geometry and persistence. Keep execution one-shot: no periodic
  correction, geometry watcher, or autostart daemon.
- Keep portable source free of home paths, session/captured identities, and
  private fits. Recalibrate and deliberately edit the profile for layout changes.

## Read the operational context when needed

- For setup or runtime dependencies, read README **Quickstart after a distro hop**
  and **Dependencies**; for usage, read **Using the layout** and **Portable profile**.
- Before changing ownership, apply, restore, padding, or save verification, read
  README **Persistence and restore**. Preserve these behavioral anchors:
  - Save originals before mutation; repeated apply retains the first originals.
  - Claim only synchronous per-desktop completed/partial mutation proof;
    preflight rejection or later live snapshots cannot claim unrelated edits.
  - Restore only backed-up desktops on the selected display; preserve conflicts
    and recovery snapshots, and restore owned plugins after the last output.
  - Restore child padding after the recursive root autosave pulse; nonuniform
    overrides survive in the live tree, while KWin persists only root padding.
  - Wait beyond KWin's save debounce and verify its persisted settings.
- Keep unique one-shot plugin load/run/unload and transient D-Bus reporter
  cleanup scoped to that invocation, including failure paths.
- Preserve unrelated plugins and configuration. Never directly write native
  `[Tiling]` settings or restart/reconfigure KWin.

## Contribution workflow

- Validate native behavior first with hermetic Python and Node semantics-aware
  mocks in `test_native_layout.py` and `test_native_layout.js`.
- Use synthetic identities and temporary config/state; tests never autoapply
  changes to a live desktop.
- Focused checks: `python3 -B -m unittest test_native_layout -v` and
  `node --test test_native_layout.js`. For full test commands, read README **Tests**.
- For explicitly authorized live validation, use a disposable client matched
  by exact identity and native tiles on the selected output and intended desktop.
  Preserve user work windows; do not restart KWin.
- XDG recovery state lives outside the clone: preserve it during repository edits.
  Keep ignored measurements, backups, and live receipts private; consult README
  **Persistence and restore** before recovery and **Calibration and retained
  legacy code** before measurement work.
