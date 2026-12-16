# Space Unicorn

A Tildagon badge app for controlling the **EMF26 Space Unicorn hexpansion** — an
ATtiny85 I²C slave (address `0x40`) that drives WS2812 NeoPixels. The app gives a
**tile-based UI** on the round display, one option group per screen, applying
every change live over I²C.

Built to match the firmware in
[tildagon-space-unicorn-hexpansion](https://github.com/Corteil/tildagon-space-unicorn-hexpansion).

## Features

A carousel of tiles, navigated with **Left / Right**:

| Tile        | What it does                                                                 |
|-------------|------------------------------------------------------------------------------|
| **Output**  | Switch between Pattern / Solid colour / Off.                                  |
| **Pattern** | Choose one of the 10 firmware patterns (Solid, Chase, Rainbow, Twinkle, …).   |
| **Palette** | Load one of the 8 predefined palettes; swatches show primary/secondary.       |
| **Colour**  | Edit the primary (foreground) colour R/G/B. Defaults to white on black.       |
| **Speed**   | Animation speed — **higher = faster** (the firmware register is inverted).    |
| **LEDs**    | Active LED count (1–64).                                                      |
| **Param 1** | Pattern-specific (see below); greyed out for patterns that ignore it.         |
| **Reset**   | Restore the firmware defaults.                                                |
| **Firmware**| Firmware version read from the Space Unicorn (2.1+); "2.0 or older" if it has no version marker. A firmware the app doesn't support gets a notice at start (OK to go on). |

**Param 1** is only meaningful for two patterns:

* **Retro Blink** — number of LEDs flipped per frame (1–8).
* **Rainbow Mtx** — grid wiring: **Row** (row-major) or **Zigzag** (serpentine).

The badge's own 12-LED ring is left to its normal pattern, **except** on the
Colour tile, where it previews the colour you are editing and is handed back when
you leave the tile or close the app.

## Controls

* **Left / Right** — previous / next tile.
* **Up / Down** — change the current tile's value.
* **Confirm (OK)** — context action (cycle R→G→B on the Colour tile; trigger the
  factory reset on the Reset tile).
* **Cancel (F)** — exit the app. Reopen it from the **Apps** menu (the installed
  copy) or by **re-inserting** the hexpansion (the resident copy auto-opens).

## How it's launched

On Tildagon OS v2, an app stored on a hexpansion EEPROM is started in the
*background* and is **not** listed in the launcher, so this app ships in two
complementary ways:

1. **Resident on the EEPROM** — when the hexpansion is inserted the badge mounts
   it, starts the app with a `HexpansionConfig`, and the app **foregrounds itself**
   so it opens automatically.
2. **Installed in `/apps`** — gives a permanent **Space Unicorn** entry in the Apps
   menu so it can be reopened at any time after exiting.

On current firmware, pressing **F** fully stops the app so the two copies never
run at once. On firmware that includes
[badge-2024-software#321](https://github.com/emfcamp/badge-2024-software/pull/321)
the resident app instead **registers its own launcher entry** and F just
minimises — at which point the `/apps` copy is redundant and can be removed.

## How it finds the unicorn

The same `app.py` works whether it's launched resident or from `/apps`:

1. **With a hexpansion config** — uses `I2C(config.port)`.
2. **Without one** (manual `/apps` launch, or a breadboard before the EEPROM is
   programmed) — scans hexpansion ports 1–6 for a device at `0x40`.

## Identity

| Field            | Value                                   |
|------------------|-----------------------------------------|
| Vendor ID (VID)  | `0x1969` (Corteil)                      |
| Product ID (PID) | `0x5355` — ASCII "S"+"U"                |
| Friendly name    | `Space Unicorn`                         |
| EEPROM           | ST **M24256E** — 256 Kbit / 32 KB, 64-byte page |

## Install

Requirements: **Tildagon OS v2.0.0+** and a Space Unicorn hexpansion at I²C
`0x40`. Find the badge's COM port with `mpremote devs` (the `303a`/`16d0`
device); substitute it for `COM13` below.

Build the bytecode once:

```powershell
pip install mpy-cross        # one-time
python -m mpy_cross app.py   # produces app.mpy
```

### 1. Programme the EEPROM (resident, plug-and-play)

Set the `port` near the top of `prepare_eeprom.py` to the port the unicorn is in,
then write the header, a fresh filesystem and the app:

```powershell
mpremote connect COM13 run prepare_eeprom.py
mpremote connect COM13 run mount_hexpansion.py + fs cp app.mpy :/hexpansion/app.mpy
```

`prepare_eeprom.py` formats and writes the hexpansion header; `mount_hexpansion.py`
re-mounts the existing filesystem (no reformat) so the app can be copied — also
use it on its own to push later updates.

### 2. Install the menu copy (`/apps`)

The launcher loads each app as a **folder**, so a bare `.mpy` will not load:

```powershell
mpremote connect COM13 fs mkdir :/apps/space_unicorn ^
  + fs cp app.mpy       :/apps/space_unicorn/app.mpy ^
  + fs cp metadata.json :/apps/space_unicorn/metadata.json ^
  + fs cp tildagon.toml :/apps/space_unicorn/tildagon.toml
```

Doing both gives plug-and-play auto-open *and* a permanent menu entry. Reboot the
badge (`mpremote connect COM13 reset`) after installing.

## Registry submission

To register the hexpansion with EMF, copy `app.py` and `eeprom.json` to
`hexpansion-firmwares/0x1969/0x5355/` and open a PR per that repo's workflow.

## Files

| File | Purpose |
|------|---------|
| `app.py` | The control app (`SpaceUnicornApp`, `__app_export__`). |
| `eeprom.json` | Hexpansion EEPROM manifest (registry format). |
| `prepare_eeprom.py` | Write the EEPROM header + a fresh filesystem (M24256E). |
| `mount_hexpansion.py` | Mount the existing EEPROM filesystem to copy/update the app. |
| `metadata.json`, `tildagon.toml` | Metadata for the `/apps` install. |

## Credits & references

* [tildagon-space-unicorn-hexpansion](https://github.com/Corteil/tildagon-space-unicorn-hexpansion) — the
  ATtiny85 NeoPixel firmware and I²C register map this app drives.
* [emfcamp/badge-2024-software](https://github.com/emfcamp/badge-2024-software) —
  Tildagon OS (app framework, hexpansion API, `ctx` drawing).
* [Tildagon documentation](https://tildagon.badge.emfcamp.org/).

## License

MIT
