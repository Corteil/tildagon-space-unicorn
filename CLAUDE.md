# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A MicroPython app for the [Tildagon badge](https://tildagon.badge.emfcamp.org/) (EMF Camp 2026) that controls the **Space Unicorn hexpansion** — an ATtiny85 I²C slave at address `0x40` that drives WS2812 NeoPixels. Requires **Tildagon OS v2.0.0+**.

The app runs on the badge's microcontroller (RP2040), not on a desktop. There is no local build step beyond compiling to bytecode; there are no tests.

## Building

Compile `app.py` to bytecode (required once before deploying):

```powershell
pip install mpy-cross
python -m mpy_cross app.py   # produces app.mpy
```

## Deploying to the badge

Find the badge's COM port with `mpremote devs` (the `303a`/`16d0` device).

**First-time EEPROM setup** (writes header + fresh filesystem):
```powershell
# Edit `port` in prepare_eeprom.py to match the hexpansion port (1–6)
mpremote connect COMxx run prepare_eeprom.py
```

**Copy/update the resident app on EEPROM:**
```powershell
# Edit `port` in mount_hexpansion.py to match the hexpansion port (1–6)
mpremote connect COMxx run mount_hexpansion.py + fs cp app.mpy :/hexpansion/app.mpy
```

**Install the `/apps` menu copy** (optional, for launcher access):
```powershell
mpremote connect COMxx fs mkdir :/apps/space_unicorn ^
  + fs cp app.mpy       :/apps/space_unicorn/app.mpy ^
  + fs cp metadata.json :/apps/space_unicorn/metadata.json ^
  + fs cp tildagon.toml :/apps/space_unicorn/tildagon.toml
```

Reboot after installing: `mpremote connect COMxx reset`

## Architecture

### Launch modes

The same `app.py` serves two launch contexts, distinguished by whether a `HexpansionConfig` is passed to `__init__`:

- **Resident (EEPROM)** — badge OS starts it in the background with a `config` holding the hexpansion port; the app immediately emits `RequestForegroundPushEvent` to surface itself. Cancel (`F`) minimises (if `HexpansionAppLauncherAddEvent` is available from PR #321) or fully stops.
- **Menu (`/apps`)** — launched with `config=None`; scans ports 1–6 for a device at `0x40`. Cancel always fully stops.

The `_can_relaunch` flag gates minimise-vs-stop behaviour and is set when both the resident path and the PR #321 launcher event are available.

### Tile system

`SpaceUnicornApp` holds a list of `Tile` subclasses in `self.tiles`. Each tile owns one logical control:

| Tile | Controls |
|------|----------|
| `OutputTile` | Pattern / Solid / Off mode (CTRL register) |
| `PatternTile` | Active pattern (REG_PATTERN, 0–9) |
| `PaletteTile` | Predefined palette (REG_PAL_SEL, 0–7) |
| `ColourTile` | Primary R/G/B (REG_GLB_*); also takes over the badge LED ring for live preview |
| `SpeedTile` | REG_SPEED — UI shows `256 - register` so higher = faster |
| `NumberTile` | Generic numeric register (used for LEDs / REG_N_LEDS) |
| `ParamTile` | REG_PARAM1; adapts title and range to the active pattern |
| `ResetTile` | Writes CTRL_RST then re-reads state |

Navigation (`_goto`) calls `on_leave` / `on_enter` on the outgoing / incoming tile. `ColourTile.on_enter` emits `PatternDisable` and takes the badge ring; `on_leave` returns it.

### I²C register map

Colour registers are in WS2812 G/R/B wire order but `self.prim` / `self.sec` are stored R/G/B. `write_primary()` / `write_secondary()` handle the reorder. `read_state()` seeds the in-memory mirror from live device registers on connect.

### Key files

| File | Role |
|------|------|
| `app.py` | Entire app (`SpaceUnicornApp`, `__app_export__`) |
| `prepare_eeprom.py` | One-time EEPROM format + header write (edit `port` before running) |
| `mount_hexpansion.py` | Mount existing EEPROM FS for app updates (edit `port` before running) |
| `eeprom.json` | Hexpansion registry manifest (VID `0x1969`, PID `0x5355`) |
| `metadata.json`, `tildagon.toml` | Metadata for the `/apps` launcher install |
