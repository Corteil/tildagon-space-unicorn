# Space Unicorn

A Tildagon badge app for controlling the **EMF26 Space Unicorn hexpansion** — an
ATtiny85 I²C slave (address `0x40`) that drives WS2812 NeoPixels. The app gives a
**tile-based UI** on the round display, one option group per screen, applying
every change live over I²C. Settings save themselves to the ATtiny's EEPROM two seconds after
the last change (and when you leave the app), so the strip comes back as you left it after a
power cut. The top of the screen says **not saved** (amber) while a change is waiting and
**saved** (green) for two seconds after it is written.

Built to match the firmware in
[tildagon-space-unicorn-hexpansion](https://github.com/Corteil/tildagon-space-unicorn-hexpansion).

## Features

A carousel of 14 tiles, navigated with **Left / Right**:

| # | Tile | What it does |
|---|------|--------------|
| 1 | **Output** | Pattern / Solid (primary colour) / Off / Direct (the Matrix Editor's picture) / **Ring** (the badge's LED ring copied onto the strip, see below). |
| 2 | **Pattern** | One of the 11 firmware patterns: Off, Solid, Chase, Blink, Alternate, Wipe, Twinkle, Rainbow, Rainbow Mtx, Retro Blink, Larson. |
| 3 | **Settings** | The current pattern's own settings (see below); "n/a" for patterns without any. With Output on **Ring**: the mirror's gain. |
| 4 | **Speed** | Animation speed, **higher = faster** (the firmware register is inverted). |
| 5 | **LEDs** | Number of LEDs on the strip, 1–1000. |
| 6 | **Matrix** | Matrix width in columns (1–64); shows the grid as columns × rows. |
| 7 | **Palette Ed.** | Choose one of the 16 palette slots; **OK** opens it in the Colour tile. Slots 0 and 1 are the primary and secondary colours. |
| 8 | **Colour** | Edit R, G, B of the chosen slot: **OK** picks the channel, **Up / Down** change it. Editing slot 0 previews the colour on the badge's LED ring. |
| 9 | **Preset Pal.** | Load a predefined palette into the primary and secondary colours: User, Fire, Ocean, Forest, Party, Mono White, Rainbow, Heat. |
| 10 | **Matrix Ed.** | Paint the strip pixel by pixel as a grid (switches Output to Direct); see below. |
| 11 | **Fallback** | The pattern the Space Unicorn runs at power-on and after the idle timeout; the idle timeout (off, or 5–255 s in steps of 5); **OK** steps through them, then to **Save now** (saves at once) / **All saved**. |
| 12 | **Reset** | **OK** puts the firmware defaults back. |
| 13 | **LED Type** | The strip's colour order (GRB for WS2812, RGB, BRG, RBG, GBR, BGR) and type (RGB or RGBW), a colour **Test**, and **Set colours**; see below. Needs firmware 2.2. |
| 14 | **Firmware** | Firmware version read from the Space Unicorn (2.1+); "2.0 or older" if it has no version marker. A firmware the app doesn't support gets a notice at start (OK to go on). |

**Settings** for each pattern (**OK** moves to the next one where there are two):

| Pattern | Settings |
|---------|----------|
| Chase | Tail, 1–8 |
| Twinkle | Density, 1–8 |
| Rainbow | Hue Step, 1–255 |
| Rainbow Mtx | Wiring (Row or Zigzag), Columns 1–64 |
| Retro Blink | Flips per frame, 1–8 |
| Larson | Tail, 1–32 |

Each pattern keeps its own settings, so switching patterns doesn't carry one pattern's value
into another.

**Ring mirror** (Output = **Ring**): the strip shows whatever the badge's 12-LED ring shows, the
pattern from the badge's LED settings or any app that draws on the ring, stretched along the strip
(or sampled from it, on strips shorter than 12). It keeps running with the app closed or minimised,
and pauses while another app draws on the strip. The ring is normally dimmed by the badge's
"Pattern brightness" setting; the strip shows it at the same level by default (**x1**, bright
enough on a strip). The **Gain** on the Settings tile can raise it: x2, x5, x10, or **Auto**, which
undoes the ring's dimming. Ring mode and the gain are remembered across restarts.
With firmware 3.0 it is in full colour; on older firmware it uses the 16-colour path, so smooth
rainbows band a little.

**LED Type** (firmware 2.2+): for strips other than plain WS2812s. **OK** steps through
**Order**, **Type**, **Test** and **Set colours**; **Up / Down** change the one shown. **Test** lights
the whole strip red, green, blue or white, so you can see if the order is right. **Set colours**
finds the order for you (the same way as the X-mass lights): **Up / Down** starts it, the strip lights
one colour channel at a time, and you pick the colour you see (**Up / Down**, then **OK**). After two
answers the order is set and the strip should be red. **F** stops the questions. On RGBW strips
the white part of each colour goes to the white LED. The Space Unicorn keeps the setting itself, so
it is right at power-on without the app, and Reset leaves it alone.

**Matrix Editor:**

* **OK** starts editing. The arrows move the cursor; **OK** paints the cell with the pen colour.
* **Hold OK** to pick the pen: **Up / Down** go through the 16 palette colours (shown as a border
  round the grid); **hold OK** again to keep it, or **F** to leave it unchanged.
* **Hold F** erases the cell under the cursor. **F** goes back to the preview, where **Left /
  Right** move on through the tiles.

The badge's own 12-LED ring is left to its normal pattern, **except** on the
Colour tile, where it previews the colour you are editing and is handed back when
you leave the tile or close the app.

## Controls

* **Left / Right**: previous / next tile.
* **Up / Down**: change the current tile's value.
* **OK**: the tile's action (open a palette slot, pick a colour channel, step through settings,
  save, reset). A long hold of **OK** is used by the Matrix Editor.
* **F**: leave a mode, or exit the app. Reopen it from the **Apps** menu (the installed
  copy) or by **re-inserting** the hexpansion (the resident copy auto-opens).
* While another app is drawing on the strip (see below) the screen says **LEDs in use** and only
  **F** works.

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

## Control through other apps (NeoPixel capability)

The app provides the badge's
[neopixels](https://tildagon.badge.emfcamp.org/capabilities/registry/neopixels/) and
[merged_neopixels](https://tildagon.badge.emfcamp.org/capabilities/registry/merged_neopixels/)
capabilities, so any app can draw on the Space Unicorn's strip the same way it would on
any other NeoPixel hexpansion. The app must be running: the copy on the hexpansion's
EEPROM starts when the hexpansion is plugged in, and on firmware with
[badge-2024-software#321](https://github.com/emfcamp/badge-2024-software/pull/321) it keeps
running after **F** (older firmware stops it).

```python
from system.capabilities.utils import get_running_apps_by_capability

NEOPIXELS = "https://tildagon.badge.emfcamp.org/capabilities/registry/neopixels/"

for led_app in get_running_apps_by_capability(NEOPIXELS):
    if led_app.led_owner is None:
        led_app.led_owner = self              # take the strip
    if led_app.led_owner is self:
        led_app.leds.fill((255, 0, 64))
        led_app.leds[0] = (0, 255, 0)
        led_app.leds.write()

# ...and when you're done, hand it back:
for led_app in get_running_apps_by_capability(NEOPIXELS):
    if led_app.led_owner is self:
        led_app.led_owner = None
```

* **`leds`** behaves like `neopixel.NeoPixel`: `len()`, `leds[i] = (r, g, b)`, `leds[i]`,
  `fill()`, `write()`. Colours are 0–255, or floats 0.0–1.0 as fractions of full.
  Each `write()` sends the frame in one I²C transaction.
* **`led_owner`**: set it to your app before drawing and back to `None` when you're
  finished. While another app holds it, the Space Unicorn's own screen shows **LEDs in
  use** and its tiles do nothing. When the strip is handed back, the pattern, palette,
  Direct-mode picture and idle timeout it had before are put back. A lease left behind
  by an app that has stopped is dropped after about a second.
* **`inner_leds`** is the whole strip, with the length set on the **LEDs** tile (at
  most 352). `inner_leds.brightness` (0.0–1.0) dims every frame. This is a useful power
  limit when the strip runs from the badge with nothing on the external power input.
* **`LED_GROUPS`** and **`setup_led_group(name)`** (merged_neopixels) give `leds` a
  logical layout, worked out from the LED count and the **Matrix** tile's columns:

  | Group | `leds[i]` is |
  |-------|--------------|
  | `line` | LED *i* (the default) |
  | `mirror` | LED *i* and its mirror image from the other end |
  | `ring12` | one twelfth of the strip, to match the badge's 12-LED ring |
  | `rows` | row *i* of the matrix |
  | `columns` | column *i* of the matrix |
  | `zigzag` | cell *i* in reading order on a serpentine-wired matrix |

**Colours.** With firmware **3.0** or later the hexpansion has a full-colour frame buffer,
and the app uses it whenever the strip fits: every colour exact (24-bit) up to **117 LEDs**,
16-bit colour up to 176 and 12-bit up to 234. Frames go in writes of about 200 bytes, so
other badge hardware on the shared I²C bus isn't kept waiting.

Longer strips, and older firmware, use the 16-colour path: a picture from 16 palette colours
(index 0 is off), so a frame with up to **15 colours** (black is free) is shown exactly. A
frame with more, such as a rainbow, is shown with the 15 most-used groups of similar colours,
each as its average. Flat colours and simple effects look right; smooth fades show bands.

Measured on the badge (whole `write()`, rainbow frames):

| LEDs | Full colour | 16 colours |
|-----:|-------------|-----------|
| 8 | 3.1 ms (RGB888) | 4.7 ms |
| 64 | 15.5 ms (RGB888) | 19.1 ms |
| 117 | 27.9 ms (RGB888) | 32.2 ms |
| 176 | 36.2 ms (RGB565) | 52.8 ms |
| 234 | 33.6 ms (RGB444) | 72.3 ms |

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
python -m mpy_cross -march=xtensawin -O3 app.py   # produces app.mpy (-march needed: native code; same flags as the EMF registry)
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

## Space Unicorn firmware

The app works with every 2.x and 3.x firmware and uses what the chip has (it reads the version and,
from 3.0, a capabilities register):

| Firmware | What the app gets |
|----------|-------------------|
| 2.0 | Patterns, palettes, Direct mode, 16-colour pixels |
| 2.1 | + version number (Firmware tile) |
| 2.2 | + LED Type tile (colour order, RGBW) |
| 3.0 | + full colour for strips up to 234 LEDs |

The ATtiny's firmware lives in
[tildagon-space-unicorn-hexpansion](https://github.com/Corteil/tildagon-space-unicorn-hexpansion).
Today it can only be flashed with an AVR ISP programmer (e.g. Atmel-ICE) on the board's 6-pin
header. Planned: flashing from a badge with the SWD Programmer app and a proto hexpansion, and an
I²C bootloader so later updates go through the slot (the firmware repo's `plans/I2C_BOOTLOADER.md`).

## Files

| File | Purpose |
|------|---------|
| `app.py` | The control app (`SpaceUnicornApp`, `__app_export__`). |
| `eeprom.json` | Hexpansion EEPROM manifest (registry format). |
| `prepare_eeprom.py` | Write the EEPROM header + a fresh filesystem (M24256E). |
| `mount_hexpansion.py` | Mount the existing EEPROM filesystem to copy/update the app. |
| `metadata.json`, `tildagon.toml` | Metadata for the `/apps` install (`tildagon.toml` also lists the capabilities for the app store). |
| `tests/test_neopixels.py` | PC tests of the NeoPixel capability, Ring, LED Type and frame buffer (`python3 tests/test_neopixels.py`), with stand-ins for the badge firmware and a fake ATtiny. |
| `tests/reference_pack.py` | The old 16-colour packer, kept so a test can check the new one gives the same bytes. |
| `tools/led_test_app/` | A small app that uses the capability (8 scenes), for testing on a badge. |
| `plans/` | Design notes: the NeoPixel capability and I²C throughput (full colour). |
| `HANDOVER.md` | Where the work stands: repos, what is on the hardware, tests, next steps. |

## Credits & references

* [tildagon-space-unicorn-hexpansion](https://github.com/Corteil/tildagon-space-unicorn-hexpansion) — the
  ATtiny85 NeoPixel firmware and I²C register map this app drives.
* [emfcamp/badge-2024-software](https://github.com/emfcamp/badge-2024-software) —
  Tildagon OS (app framework, hexpansion API, `ctx` drawing).
* [Tildagon documentation](https://tildagon.badge.emfcamp.org/).

## License

MIT
