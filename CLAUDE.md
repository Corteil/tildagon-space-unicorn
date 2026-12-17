# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A MicroPython app for the [Tildagon badge](https://tildagon.badge.emfcamp.org/) (EMF Camp 2026) that controls the **Space Unicorn hexpansion** — an ATtiny85 I²C slave at address `0x40` that drives WS2812 NeoPixels. Requires **Tildagon OS v2.0.0+**.

The app runs on the badge, not on a desktop. There is no local build step beyond compiling to bytecode. `tests/test_neopixels.py` tests the NeoPixel capability on a PC (`python3 tests/test_neopixels.py`) with stand-ins for the badge firmware and a fake ATtiny register file; nothing else is tested, and none of it proves behaviour on the badge. The firmware lives in a separate repo: [Corteil/tildagon-space-unicorn-hexpansion](https://github.com/Corteil/tildagon-space-unicorn-hexpansion).

## Building

Compile `app.py` to bytecode (required once before deploying):

```powershell
pip install mpy-cross
python -m mpy_cross -march=xtensawin -O3 app.py   # produces app.mpy
```

These are the EMF registry's own flags (`hexpansion-firmwares/build.sh`: `-march=xtensawin -O3`,
from `app.py` + `USE_MPY`; the registry won't take `.mpy` files), so what is tested is what ships.
`-march=xtensawin` (the badge's ESP32-S3) is required: `_pack_grouped()` uses
`@micropython.native`, and without it mpy-cross stops with "invalid arch". `-O3` drops line
numbers from tracebacks; it is used for test copies too because the EEPROM is tight (32 KB;
app.mpy is about 22.6 KB, the registry's size check puts it near 76%). Delete the old app.mpy
before copying the new one. The app store (`/apps`) copy may ship `.mpy` files, as Ace Commander
does.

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

Reboot after installing: `mpremote connect COMxx reset`

The app is EEPROM-resident only. The badge OS handles relaunching it when the hexpansion is re-inserted.

## Architecture

### Firmware v2 (buffer-free streaming)

The ATtiny85 firmware no longer holds a 192-byte RGB frame buffer. Instead it streams each LED's colour inline as the WS2812 signal is clocked out, computing colours on the fly per pattern. This removes the 64-LED ceiling — LED count is limited only by power and frame rate.

The firmware also holds a 16-colour user palette (48 bytes at `0x20–0x4F`) and a 4-bit index buffer (176 bytes at `0x50–0xFF`) for the Direct output mode.

EEPROM fallback: the ATtiny85 saves the current state to its internal EEPROM when `CTRL_SAVE` is asserted (it writes only the bytes that changed). On power-on it reloads that state. The app autosaves: `_autosave()` (from `background_update`) compares `_settings_sig()` with what was last saved and asserts `CTRL_SAVE` once the settings have stayed changed for `AUTOSAVE_MS` (2 s), at once when the app is left, never while another app holds the strip. An inactivity timer (`REG_IDLE_TO`) switches to the fallback pattern when no I²C traffic is seen for the configured number of seconds.

### Register map (firmware v2)

```
0x00  CTRL         bit0=RST  bit1=GLB  bit2=PAT_EN  bit3=IDX_EN  bit4=SAVE
0x01  PATTERN      0–10
0x02  SPEED        1=fast  255=slow
0x03  FALLBACK     pattern ID for EEPROM boot default / inactivity fallback
0x04  N_LEDS_LO  } 16-bit LED count
0x05  N_LEDS_HI  }
0x06  N_COLS       matrix columns (0 treated as 8)
0x07  IDLE_TO      inactivity timeout in seconds (0=disabled)
0x08  PARAM1       pattern-specific
0x09  PARAM2       pattern-specific (e.g. rainbow hue step)
0x0A  PAL_SEL      0=user 16-colour  1–7=predefined
0x0B  LED_TYPE     bits 0-2 order (0=GRB 1=RGB 2=BRG 3=RBG 4=GBR 5=BGR), bit 3 RGBW (2.2+;
                   kept by RST, stored in the ATtiny's EEPROM at once)
0x0D  CAPS         read-only (3.0+): bit0 LED_TYPE, bit1 frame buffer
0x0E  FW_MAJOR     firmware version, read-only (2.1+; older firmware reads 0)
0x0F  FW_MINOR

0x16  FB_FMT       frame buffer format 0=RGB888 1=RGB565 2=RGB444 (3.0+)
0x17  FB_PTR_LO  } byte pointer into the frame buffer
0x18  FB_PTR_HI  }
0x19  FB_DATA      data port: fb[ptr++], the register address doesn't move
0x1A  FB_SIZE_LO } read-only: 352
0x1B  FB_SIZE_HI }
0x1C  STACK_FREE   read-only: least free stack the firmware has seen
CTRL  bit5 FB_EN (show the frame buffer)  bit6 SHOW (send the frame; clears itself)

0x10  GLB_G   0x11 GLB_R   0x12 GLB_B   (primary colour, WS2812 G/R/B order)
0x13  SEC_G   0x14 SEC_R   0x15 SEC_B   (secondary colour)

0x20–0x4F  16-colour user palette  (16 × 3 bytes, G/R/B order each)
0x50–0xFF  4-bit index buffer      (176 bytes = 352 LEDs; used when IDX_EN set)
```

Colour registers are in WS2812 G/R/B wire order. The app stores colours internally as R/G/B and reorders on write. Palette slots 0 and 1 are aliases for primary and secondary.

### Pattern list

| ID | Name | Buffer-free method | PARAM1 | PARAM2 |
|----|------|--------------------|--------|--------|
| 0 | Off | Always (0,0,0) | — | — |
| 1 | Solid | Always primary colour | — | — |
| 2 | Chase | Brightness = primary >> distance from head | tail length 1–8 | — |
| 3 | Blink | Global toggle | — | — |
| 4 | Alternate | `i & 1` → primary or secondary | — | — |
| 5 | Wipe | `i < pos` → primary else off | — | — |
| 6 | Twinkle | LFSR per-LED phase + brightness fade | density 1–8 | — |
| 7 | Rainbow | `hue_to_rgb(pos + i × PARAM2)` | — | hue step (default 5) |
| 8 | Rainbow Mtx | Diagonal hue across N_COLS × N_ROWS grid | wiring (0=row, 1=zigzag) | — |
| 9 | Retro Blink | LFSR-deterministic per-LED toggle | flips/frame 1–8 | — |
| 10 | Larson | Bouncing eye, tail fades with distance | tail length 1–32 | — |

### Tile system

`SpaceUnicornApp` holds 14 `Tile` subclasses in `self.tiles`. Navigation uses LEFT/RIGHT (carousel) and UP/DOWN (value). `CONFIRM` performs a tile-specific action; some tiles (ColourTile, SettingsTile, FallbackTile) use it to cycle through sub-settings.

Tile `left()` / `right()` methods return `True` to consume a directional press and suppress carousel navigation. `MatrixEditorTile` uses this to move the cursor; returning `False` at the column boundary lets the user exit the tile naturally.

| # | Tile | Controls |
|---|------|----------|
| 0 | `OutputTile` | Pattern / Solid / Off / Direct (index buffer) / Ring (badge ring mirror) |
| 1 | `PatternTile` | Active pattern (0–10) |
| 2 | `SpeedTile` | REG_SPEED — UI shows `256 - register` so higher = faster |
| 3 | `LEDsTile` | 16-bit N_LEDS (1–1000) |
| 4 | `MatrixTile` | N_COLS; displays computed N_ROWS = N_LEDS ÷ N_COLS |
| 5 | `PaletteEditorTile` | Navigates 16 palette slots; CONFIRM drills into ColourTile |
| 6 | `ColourTile` | Edits R/G/B of the selected palette slot; ring preview for slot 0 |
| 7 | `PredefinedPaletteTile` | Loads a firmware predefined palette into user slots 0 & 1 |
| 8 | `MatrixEditorTile` | Per-cell painter for the index buffer; enters Direct mode on open |
| 9 | `SettingsTile` | Context-sensitive PARAM1/PARAM2/N_COLS per pattern |
| 10 | `FallbackTile` | FALLBACK pattern, IDLE_TO timeout, EEPROM save |
| 11 | `ResetTile` | Writes CTRL_RST then re-reads state |
| 12 | `LedTypeTile` | `REG_LED_TYPE` (2.2+, `led_type` None before): Order / Type / Test / Set colours. Set colours lights wire byte k by lighting colour `"RGB".index(order[k])` (`colour_test_colour`), two answers give the order (`order_from_answers`). Test lighting uses Solid + the primary registers; `led_test` stops the ring mirror; `on_leave` / F put the output back |
| 13 | `FirmwareTile` | Shows the firmware version (`fw_status()`: ok / old = no marker / bad = not 2.x or 3.x (`FW_MAJORS_OK`); bad also gets a start-up notice, OK dismisses) |

### NeoPixel capability

The research and plan (how NeoPixels and capabilities work on the badge, firmware options for
more colours, work order) are in `plans/NEOPIXEL_CAPABILITY.md`.
How many full-colour LEDs the badge's I²C link can drive (133 kHz shared bus, ATtiny RAM, frame buffer
and gradient modes, measurements to make) is planned in `plans/I2C_THROUGHPUT.md`.
Firmware updates without a programmer: the firmware repo's `plans/I2C_BOOTLOADER.md` and the SWD
Programmer's `~/Code/swd_hexpansion/plans/AVR_ISP.md`. Where everything stands: `HANDOVER.md`.

`SpaceUnicornApp` provides the badge's `neopixels` and `merged_neopixels` capabilities
(`CAP = ["@neopixels/", "@merged_neopixels/"]`; the contract is in the badge docs,
`docs/capabilities/registry/neopixels.md` and `merged_neopixels.md`). Other apps find it with
`get_running_apps_by_capability(...)`, take `led_owner`, draw through `leds` and hand it back.

- **Full colour (firmware 3.0):** `read_fw_version()` sets `fb_size` from CAPS/FB_SIZE (0 = none).
  `UnicornPixels.fb_format()` picks RGB888 if 3n fits, else RGB565, else RGB444, else None
  (16-colour path). `pack_fb()` fills `_fb` = format, pointer, pixels (plain bytecode: native saved
  little, the bus is most of the time, and cost 1.4 KB). `_write_fb()` sends one write from
  FB_FMT, then `FB_CHUNK`-byte writes from FB_PTR (the pointer goes in the two already-sent bytes
  before each chunk, so no copies), then CTRL = FB_EN|SHOW. The buffer overlays the palette and
  index buffer: `_px_restore`, leaving Ring and `save_to_eeprom` (while `_px_active`) write the
  palette back. `_px_take(ctrl)`: None for the FB path; `_was_fb` puts IDX_EN back if the strip
  grows past the buffer. The fake ATtiny in the tests has the data port and decodes the formats.
- `UnicornPixels` (`inner_leds`) is NeoPixel-shaped and keeps R,G,B on the badge. On the
  16-colour path (older firmware, or longer strips) `write()` picks
  up to 15 colours for the frame (`pack()`: exact if 15 or fewer, else `_pack_grouped()` keeps the
  15 most-used 2-bit-per-channel groups, averaged) and sends palette slots 1-15 plus the index buffer
  in one write from 0x23 to 0xFF. At most 352 LEDs (`IDX_MAX_LEDS`). `brightness` scales the frame.
  `pack()` is whole-number only and reuses scratch lists made in `__init__` (no dicts or keyed sorts
  per frame; that made many-colour frames slow on the badge). `tests/reference_pack.py` keeps the old
  version, and a test checks the new one gives the same bytes on 400 random frames.
- The first frame switches the ATtiny to Direct mode with no idle timeout (`_px_take`). When the
  lease goes back to `None`, or its holder stops (checked every `OWNER_CHECK_MS`),
  `_check_leds` restores the palette, idle timeout and output (`_px_restore`). It runs in
  `background_update` (every 50 ms, foreground or not) and in `update`.
- While another app holds the lease, `update` ignores everything but F, and `draw` shows "LEDs in use".
- `LED_GROUPS` are rebuilt from `n_leds` / `n_cols` (`_rebuild_leds`, through `_leds_changed`
  whenever either changes): line, mirror, ring12, rows, columns, zigzag.
- The capability lives on a "host": the EEPROM (resident) copy when one is running. A `/apps` copy
  opened alongside it sets its own `CAP = []` and its `led_owner` / `leds` properties read the
  resident copy's, so there is one lease for one strip.
- The badge reads `CAP` for any app with no `tildagon.json`. `tildagon.toml` repeats the
  capabilities for the app store; keep `[[metadata.providedCapabilities]]` at the end of the file,
  or the keys after it would land in that table.
- **Ring mirror** (`OUT_RING`, `_mirror()` in `background_update`): reads `tildagonos.leds[1..12]`,
  scales by the gain (`MIRROR_GAINS`, default x1 = `MIRROR_GAIN_DEFAULT`; 0 = Auto = 1 /
  `pattern_brightness`, which defaults to 0.1), maps strip
  LED i to ring LED `i * 12 // n`, and writes through `inner_leds` (the capability's pixel path) only
  when the ring changed, at most every `MIRROR_MS`, slower if a write is slow (cost × 3). It is the
  provider using its own strip (`led_owner` None), so another app's lease pauses it and its restore
  (`apply_output`) resumes it. Leaving Ring puts the palette and idle timeout back. Ring mode
  (`space_unicorn_ring`) and the gain (`space_unicorn_gain`) live in the badge's `settings`, since
  the ATtiny can't know about a badge-side mode.
- The PCB is not being changed (Brian, 2026-12-16): the badge can only reach the strip over I²C,
  through the ATtiny.

### Input

`_pressed(sys_key, joy_key=None)` checks the badge button first, then the optional joystick equivalent. Keyboard navigation keys (UP/DOWN/LEFT/RIGHT/ENTER/ESCAPE) inherit from `BUTTON_TYPES` system buttons and match automatically without any extra handling.

```python
try:
    from events.joystick import JOYSTICK_BUTTON_TYPES as _JOY
    HAS_JOYSTICK = True
except ImportError:
    HAS_JOYSTICK = False
```

Joystick A → CONFIRM, B → CANCEL, directional → navigation.

### Key files

| File | Role |
|------|------|
| `app.py` | Entire app (`SpaceUnicornApp`, `__app_export__`) |
| `prepare_eeprom.py` | One-time EEPROM format + header write (edit `port` before running) |
| `mount_hexpansion.py` | Mount existing EEPROM FS for app updates (edit `port` before running) |
| `eeprom.json` | Hexpansion registry manifest (VID `0x1969`, PID `0x5355`) |
| `metadata.json`, `tildagon.toml` | Metadata for optional `/apps` launcher install |
| `tests/test_neopixels.py` | PC tests (fake ATtiny with the data port and frame buffer formats) |
| `tests/reference_pack.py` | Old 16-colour packer, the reference for `pack()` |
| `tools/led_test_app/` | Capability consumer app for badge tests (`/apps/unicorn_led_test/`) |
| `HANDOVER.md` | State of the work across the repos, hardware, tests, next steps |
