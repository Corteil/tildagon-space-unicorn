# Space Unicorn: the NeoPixel capability

Sources read on 2026-12-16 (latest commit of each):
`emfcamp/badge-2024-software` (`modules/tildagonos.py`, `system/patterndisplay`, `system/backleds`,
`system/capabilities/utils.py`, `system/hexpansion/{config,app}.py`, `patches/micropython-lib.diff`),
`emfcamp/badge-2024-documentation` (`docs/capabilities/...`), `emfcamp/hexpansion-firmwares` (every app that
uses NeoPixels), `Corteil/tildagon-space-unicorn` and `Corteil/tildagon-space-unicorn-hexpansion`.

**Status (2026-12-16):** steps 1–3 of the work order (section 3.3) are built on branch
`claude/neopixels-capability`. The one part of step 3 still to do is updating the app copy in
`emfcamp/hexpansion-firmwares`. Tested on a PC only (`tests/test_neopixels.py`); waiting for a test on a
badge with the hexpansion before merging.

---

## 1. How NeoPixels work on the badge

### 1.1 The badge's own LEDs

- `tildagonos.leds` is `neopixel.ComposedNeoPixel(neopixel.NeoPixel(Pin(21), 19))`: one chain of 19
  WS2812s on GPIO 21. **1–12** are the front ring, **13–18** are the back LEDs (one per hexpansion port),
  and 0 is the first LED in the chain. Power is switched by `tildagonos.set_led_power(True)`.
- `neopixel` is MicroPython-lib's driver (`require("neopixel")`, frozen in). The badge patches it with extra
  classes that other apps use:
  - `ComposedNeoPixel(string, offset)`: joins several strings into one index space. It has `add_string()`,
    and if a string raises an error when written, that string is dropped.
  - `MergedNeoPixel(string, indices)`: a logical string where each logical LED is one or more physical
    LEDs. This is what "LED groups" are built from.
  - `CorrectedNeoPixel(string, [correction per LED])`, with `DimCorrection(amount)`,
    `ColourCorrection((r, g, b))` and `CallbackCorrection(fn)`.
- **Who drives the ring:** the `PatternDisplay` system app. It runs the chosen pattern (`patterns/*.py`, or
  a user pattern in `/pattern/<name>/app.py` exporting `__pattern_export__` with `next()` and `fps`) on LEDs
  1–12 through a `DimCorrection` set by the "pattern_brightness" setting. An app that wants the ring sends
  `PatternDisable()` on the event bus and `PatternEnable()` when it's done. Ace Commander already does this.
- **Who drives the back LEDs:** `BackLEDManager`. It lights the back LED of each port that has a
  hexpansion, copying the ring's colours, and flashes them green or red for emotes. It also stops on
  `PatternDisable`.

### 1.2 NeoPixels on a hexpansion

A hexpansion app is given a `HexpansionConfig`:
- `config.pin[0..3]` are the **HS pins**, real ESP32 GPIOs, for example port 1 is 39, 40, 41, 42.
- `config.ls_pin[0..4]` are the LS pins, which go through the I/O expander and are too slow for WS2812.
- `config.i2c` is the port's I²C bus.

Every NeoPixel hexpansion in the EMF registry drives its LEDs **directly from an HS pin** with
`neopixel.NeoPixel(config.pin[n], count)`:

| Hexpansion | LEDs | What it does with them |
|------------|------|------------------------|
| GooglyEye (0xf055/0x1337, 0x9009) | 2 on pin[0] | copies the two ring LEDs next to its port |
| ArcadeEdition (0x1337/0xaeae) | 12 on pin[0] | copies the ring |
| Canary (0xcafe/0x0c02) | 1 on HS_F | status LED |
| InfraRed (0x4291/0x1717, 0x1718) | 5 on pin[3] | own effects; **provides `@neopixels/`** |
| Map (0x4291/0x1830) | 76 on pin[3] | rainbow; **provides `@neopixels/`, `@merged_neopixels/`** |
| Monster (0x4291/0xface) | 2 on pin[3] | **provides the grouped LEDs** |
| keebdex keyboard (0xbad3/0x4eeb) | 9 on pin[0] | follows the ring; **provides `@neopixels/`, `@merged_neopixels/`** |

### 1.3 The capability: how other apps get at a hexpansion's LEDs

Capabilities are documents that define how apps talk to each other
(`docs/capabilities/index.md`). The badge keeps track of who provides which:

- **Providing one:** a hexpansion app sets `CAP = ["@neopixels/", "@merged_neopixels/"]` on its class.
  When the hexpansion app starts, `system/hexpansion/app.py` turns that into a manifest, replacing `@` with
  `https://tildagon.badge.emfcamp.org/capabilities/registry/`. An installed app uses
  `[[metadata.providedCapabilities]]` in its `tildagon.toml` instead (`tildagon.json` on the badge, which
  has no TOML parser).
- **Finding providers:** `get_running_apps_by_capability(url)` from `system.capabilities.utils` returns the
  **running** app objects that provide it, hexpansion apps last. The firmware doesn't drive them itself:
  consumers are ordinary user apps. Apps can also say they *require* or *support* a capability, and the
  app store uses that to suggest apps.

**`@neopixels/` contract** (`registry/neopixels.md`):

1. `leds`: a NeoPixel string, or anything that looks like one: `n`, `len()`, `[i] = (r, g, b)`, `fill()`,
   `write()`.
2. `led_owner`: the app that currently has control.
   - `None` means the provider may use the LEDs and anyone may take them.
   - A consumer sets it to itself before writing and back to `None` when it's finished. It shouldn't let
     go between frames.
   - The provider writes only while `led_owner in {None, self}`.

**`@merged_neopixels/` contract** (a superset of the above; declare both):

3. `inner_leds`: the physical string.
4. `LED_GROUPS`: a dict of name → tuple of tuples of physical indices.
5. `setup_led_group(name)`: rebuilds `leds` as that logical layout, usually with `MergedNeoPixel`.

The docs say any wrapper that looks like a NeoPixel string is acceptable as `leds`. That's what lets
the Space Unicorn take part, even though its strip is behind an ATtiny rather than on an HS pin.

(Small quirks in the docs: the consumer examples set colours as floats like `(0.4, 0, 0.2)`, which a real
`NeoPixel` rejects. The text says `@` expands to `.../capabilities/`, but the code adds `registry/`. The
Unicorn should accept floats anyway, in case someone copies the example.)

---

## 2. Where the Space Unicorn is now

- **It provides no capability.** There's no `CAP` and no `led_owner`, so `get_running_apps_by_capability`
  can't see it, and no other app can light its strip.
- Its strip is **on the ATtiny, not on an HS pin**. The PCB's HS_F–HS_I and LS_A–E are all unconnected,
  and `NEO_DATA` comes only from ATtiny PB3. So `leds` has to be a wrapper that sends colours over I²C.
- What the firmware can show per pixel right now (v2): **16 colours** through the palette (0x20–0x4F) and
  the 4-bit index buffer (0x50–0xFF), **up to 352 LEDs**, in `CTRL_IDX_EN` mode. There's no 24-bit
  per-pixel path.
- The resident app is started by the badge when the hexpansion is inserted and keeps running in the
  background. That's what a capability provider needs, because only running apps are found. It's also
  already different from the copy in the registry (`hexpansion-firmwares/0x1969/0x5355/app.py`).

---

## 3. Adding the capability: the plan

### 3.1 App: become a provider (works with today's firmware)

In `app.py`'s `SpaceUnicornApp`:

```python
CAP = ["@neopixels/", "@merged_neopixels/"]

def __init__(self, config=None):
    ...
    self.led_owner = None
    self.inner_leds = UnicornPixels(self, self.n_leds)   # the whole strip, NeoPixel-shaped
    self.setup_led_group("line")
```

- **`UnicornPixels`**, a NeoPixel-shaped class in `app.py`:
  - `n`, `__len__`, `__setitem__`, `__getitem__`, `fill`, `write`.
  - It keeps a `bytearray(3n)`, made once, in R, G, B order.
  - `__setitem__` clamps values and accepts floats ≤ 1.0 as fractions.
  - On its first `write()` it puts the ATtiny into pixel mode. With v2 firmware that's
    `CTRL = IDX_EN` and `N_LEDS`.
  - **How `write()` gets the colours to the ATtiny, with v2 firmware:**
    - If the frame has 15 colours or fewer, they are written exactly as the palette (slots 1–15).
    - If it has more (rainbows, fades), each pixel is mapped to the nearest of 15 colours. The simplest
      choice is a fixed set (a hue wheel plus white); a better one is the 15 most common colours in the
      frame.
    - The whole frame goes in **one** `writeto_mem(0x40, 0x20, palette + indices)`. 0x20–0xFF is
      contiguous and the register address auto-increments.
    - Black is index 0, which the firmware already shows as off.
- **`LED_GROUPS`**, worked out from `N_LEDS` / `N_COLS` (`MatrixTile` already holds both):
  - `"line"`
  - `"rows"` and `"serpentine"`, with the same wiring meaning as RAINBOW_MTX's PARAM1
  - `"columns"`
  - `"mirror"`: the two halves of the strip light the same
  - `"ring12"`: the strip split into 12 groups, so a consumer that only knows the badge's ring fills the
    whole strip

  `setup_led_group(name)` builds `self.leds = neopixel.MergedNeoPixel(self.inner_leds, groups)`, the same
  way Map and keebdex do.
- **Honouring `led_owner`:**
  - Every tile that changes the LEDs, and every `write_reg` that changes CTRL or a pattern, checks
    `self.led_owner in (None, self)` first.
  - While someone else holds the LEDs, the app's screen says so (for example "LEDs in use by <class
    name>") and the tiles are read-only.
  - `background_update` watches `led_owner`. When it goes back to `None` after another app had it, the
    app puts back the CTRL, pattern and palette that were there before. The palette has to be put back
    because pixel mode overwrote it.
  - The app saves those values when an owner first appears.
- **Idle timeout:** while another app holds the LEDs, set `IDLE_TO` to 0 and put it back afterwards.
  Otherwise a consumer that draws one still frame would see the ATtiny return to its fallback pattern.
- **Power:** when nothing is on J3, the strip runs from the badge's 3V3 through the ideal diode. Like Map,
  default `inner_leds` to a brightness limit (`neopixel.CorrectedNeoPixel` with `DimCorrection`, or the
  scaling done inside `UnicornPixels`). Say this in the README.
- **The `/apps` copy:** the compact `CAP` only works for hexpansion apps. The menu copy needs
  `[[metadata.providedCapabilities]]` in `tildagon.toml`, and a `tildagon.json` for the badge. Only one
  copy should provide the capability at a time. Simplest: only the resident (EEPROM) copy is the provider,
  and the `/apps` copy is just the UI. **Check on the badge** how `scheduler.app_manifests` is filled for
  `/apps` apps.
- **Optional, the app as a consumer:** a "Badge ring" output that copies the ring onto the strip
  (GooglyEye and ArcadeEdition do this) by reading `tildagonos.leds[1..12]` each frame. That lets the
  pattern app's patterns, and any app that uses the ring, show on the strip.

### 3.2 Firmware: full colour (optional, makes the capability look right)

16 colours is fine for flat colours and simple effects. Rainbows and fades band, and the 352-LED cap
stays. Firmware v3 options, from the earlier research:

- **A. 8-bit pixels in the existing buffer.** One byte per LED at 0x50–0xFF, as RGB332 or an index into a
  256-colour PROGMEM table. Up to 176 LEDs, no extra RAM, low risk.
- **B. A pass-through register (0x0B).** Each I²C byte goes straight out to the strip from the USI ISR
  while SCL is held. Full 24-bit colour, any length. It only works if the gap between bytes stays under the
  WS2812's 50 µs reset time, which needs the badge's I²C at about 400 kHz. **Measure with a scope first.**

The PCB is not being changed (decided 2026-12-16), so the badge can only reach the strip over I²C
through the ATtiny. Driving the strip straight from an HS pin is not an option.

**Done in firmware 2.1** (hexpansion PR #2, on the test board 2026-12-16): `FW_MAJOR` (0x0E) and
`FW_MINOR` (0x0F), read-only (the firmware sets them again after every I²C write; `i2c_w_mask` is in
the `i2c` submodule, so it wasn't used). Firmware 2.0 and older reads `00 00` there. The app reads
them (`read_fw_version()`, `fw_status()`, Firmware tile). Still to add: `REG_CAPS` at **0x0D** (not
0x0E, which is now FW_MAJOR), so `UnicornPixels` can pick the best path it finds (v2 palette → A → B)
without the consumer knowing. Until then the version alone says which paths exist.

### 3.3 Work order

| Step | Repo | Work | Done when |
|------|------|------|-----------|
| 1 | app | `UnicornPixels` (16-colour path), `CAP`, `led_owner`, `inner_leds`, `LED_GROUPS`, `setup_led_group` | the doc's example consumer apps light the strip on a v2 board |
| 2 | app | owner checks in tiles, restore on release, IDLE_TO handling, brightness limit, "in use" screen | handing over and back leaves the pattern as it was |
| 3 | app | README section "Control through other apps" (as Map's README), `tildagon.toml` capability lines, registry copy updated | — |
| 4 | app | optional "Badge ring" mirror output | — |
| 5 | hexpansion | v3: VERSION/CAPS registers, then route A | **Done differently (2026-12-16):** firmware 3.0 is F1 from `I2C_THROUGHPUT.md`, a 352-byte full-colour frame buffer (117 LEDs RGB888, 176 RGB565, 234 RGB444); route A dropped |
| 6 | hexpansion | route B on a branch, scope measurements | gaps measured, kept or dropped |

**Tests:** a PC test of `UnicornPixels.write()` against a fake I²C that records the bytes (palette
building, nearest colour, index packing, ownership rules). On the badge: the two example consumers from
the capability docs, plus Map-style "take over, draw, release".

**Not checked from here:** all of it on real hardware. In particular: frames per second over I²C for the
16-colour path, how `/apps` copies get their manifest, and how the badge behaves when both copies run.
