# Space Unicorn: I²C throughput for full-colour pixels

How many LEDs the badge can colour individually, in full colour, over the hexpansion's I²C link. The PCB
is not changing, so the badge reaches the strip only over I²C through the ATtiny85.

Sources: `emfcamp/badge-2024-software` (`drivers/tildagon_i2c/tildagon_i2c.{c,h}`, `tca9548a.c`), the Space
Unicorn firmware (`main.c`, `patterns.c`, `i2c/`), and the app branch `claude/neopixels-capability`.
Read on 2026-12-16. Numbers marked *estimate* are worked out, not measured.

---

## 1. The link, as the badge firmware sets it up

| Fact | Where | What it means |
|------|-------|---------------|
| **One** ESP32-S3 I²C controller (GPIO 45 SDA, 46 SCL) serves every port, through a **TCA9548A mux** at 0x77 | `tildagon_i2c.c`, `tca9548a.c` | All six hexpansions, the top board and the system bus (port 7) share one wire, one transfer at a time |
| Clock fixed at **133 kHz** (`TILDAGON_HOST_I2C_FREQ`) | `tildagon_i2c.h` | `I2C(port)` takes no `freq`. Apps can't change it without new badge firmware |
| A transfer holds the bus **mutex** until it finishes | `tca9548a_master_cmd_begin` | A long write to the Unicorn delays the system bus: button expanders (AW9523), IMU, power |
| Switching port costs one extra small write to the mux, only when the port changes | same | Almost every Unicorn write follows system-bus traffic, so count it every time |
| SCL-low (clock-stretch) timeout is set to the hardware maximum | `i2c_set_timeout(... I2C_LL_MAX_TIMEOUT)` | The ATtiny can hold SCL for milliseconds without an error |
| Transfer timeout is `100 × (3 + bytes)` ms | `tildagon_mux_i2c_transaction` | No practical limit on write length |

**Raw rate:** 9 bit times per byte (8 bits plus ACK) at 133 kHz is **67.7 µs a byte, about 14,800 B/s**.
Each transfer also costs about 0.34 ms of overhead: the mux switch, the address byte and the register
byte. Python's own time per `writeto_mem` call isn't known yet.

### On the ATtiny side

- After each STOP the firmware sends the whole strip with **interrupts off**, about **30 µs per LED**
  (24 bits × 1.25 µs). During that time any new transfer is held by clock stretching. So every frame
  costs **bus time + strip time**, one after the other, and the bus mutex is held for the stretched part
  too.
- RAM is **390 of 512 B** used, per the README's build figures:
  - the 256-byte register file;
  - about 88 B of pattern state, which pixel modes don't need: Retro Blink's 64-byte `blink_map` and
    Twinkle's 24 bytes;
  - variables and stack.
- The register file is 8-bit addressed (0x00–0xFF), so a buffer bigger than 256 B needs a pointer and data
  register rather than plain register addresses.

---

## 2. The budget (ceilings, before Python and other bus users)

Frame time = bytes × 67.7 µs + 0.34 ms + LEDs × 30 µs (*estimate*).

| Encoding | LEDs | Bytes/frame | Bus | Strip | Max fps |
|----------|-----:|------------:|----:|------:|--------:|
| 4-bit palette (**today**, 16 colours) | 120 | 105 | 7.4 ms | 3.6 ms | 90 |
| 4-bit palette (**today**) | 352 | 221 | 15.3 ms | 10.6 ms | 39 |
| 8-bit (RGB332 or 256-colour table) | 176 | 176 | 12.2 ms | 5.3 ms | 57 |
| **24-bit RGB888** | 60 | 180 | 12.5 ms | 1.8 ms | 70 |
| **24-bit RGB888** | 120 | 360 | 24.7 ms | 3.6 ms | 35 |
| **24-bit RGB888** | 240 | 720 | 49.1 ms | 7.2 ms | 18 |
| 16-bit RGB565 | 180 | 360 | 24.7 ms | 5.4 ms | 33 |
| 12-bit RGB444 | 240 | 360 | 24.7 ms | 7.2 ms | 31 |
| Gradient runs, 16 segments × 9 B | 1000 | 144 | 10.1 ms | 30 ms | 25 |

**Full 24-bit colour, sent pixel by pixel, tops out at about 140 LEDs at 30 fps, or 70 at 60 fps.** That
is the 133 kHz clock's limit, whatever the firmware does.

**Bus fairness:** a 720-byte write holds the shared bus for about 50 ms, and button reads wait that long.
So the plan caps each write at about 200 B (about 14 ms) and splits bigger frames into several writes.
That works only if the ATtiny **keeps the frame** between writes, which pass-through streaming can't do
(next section).

---

## 3. Ways to get full colour onto more LEDs

### F1. A full-colour frame buffer in the ATtiny's RAM, through a data port

**How it works:**
- New registers `FB_PTR_LO/HI` (16-bit pointer) and `FB_DATA`, a register that doesn't auto-increment.
  Each byte written to `FB_DATA` goes to `fb[ptr++]`.
- A CTRL bit `FB_EN` makes `stream_frame()` read the buffer.
- `FB_FMT` picks the pixel format: 888, 565 or 444.
- The strip is refreshed after a STOP only when a new bit, `CTRL_SHOW`, is written. So a frame can arrive
  in several writes of about 200 B without being shown half-finished.
- **Partial updates come free:** set the pointer and write only the LEDs that changed.

**Room** (*estimate*, check with `avr-size`):
- In FB mode the buffer can take the whole 0x20–0xFF register area (224 B) plus the pattern state it
  overlays (about 88 B).
- That leaves about 300–330 B: **about 105 LEDs at RGB888, 160 at RGB565, 210 at RGB444**.
- 565 and 444 are expanded to 8 bits with a small gamma table in flash (32 + 64 B), so dim colours keep
  their steps.

**Cost:**
- A firmware change to the I²C state machine: the data port, then a 16-bit pointer.
- About 300–500 B of flash. Flash is 3.7 of 8 KB.
- Writing `FB_DATA` while another app's pattern is running needs the same lease rules as now.

**Risk:** low. The strip is sent from RAM after the frame is complete, so the timing is the same as today.

### F2. Pass-through streaming (`REG_STREAM`)

- At 133 kHz there's a **58 µs gap** between bytes on the strip. That's longer than the original
  WS2812/WS2812B's 50 µs reset time, so those strips latch part-way through a frame. It only works with
  SK6812 (≥ 80 µs) or WS2812B-V5 / WS2813 (≥ 280 µs).
- The whole frame has to go in **one** transfer, because the strip latches during the gap between
  transfers. That means holding the shared bus for about 203 µs per LED: 50 ms for 240 LEDs.
- **Not recommended.** It gives no more LEDs than F1 inside a fair bus budget, and it depends on which LED
  part is fitted.

### F3. Runs and gradients drawn by the ATtiny ("vector" mode)

**How it works:**
- The badge sends a short list of segments. Each is a start LED, a length, a start colour, and either a
  colour step per LED (fixed point, 3 × 2 B) or "solid".
- The ATtiny works out each LED as it sends it, with running sums like the existing patterns use: an add
  per channel per LED, no division.
- About 9 B per segment. 20 segments fit in the 0x20–0xFF area.
- Full 24-bit colour, **any number of LEDs**, about 150 B a frame. Smooth rainbows, bars, VU meters and
  chases on 1000 LEDs at about 25 fps. At that length the strip time is the limit, not the bus.

**Limit:** it isn't per-pixel art. Content has to be made of runs and gradients.

**Cost:** firmware (a renderer like `compute_led()`) plus a badge-side helper, for example
`seg(start, n, colour, colour_end=None)`.

**Risk:** low to medium. The per-LED work must stay under the gap the strip allows between LEDs (~50 µs).
Adds only should keep it near 5 µs.

### F4. Fewer bytes for the formats that exist

- **8-bit pixels** (route A from the earlier plan): 176 LEDs, 256 colours.
- **Dirty ranges:** the register file already accepts a write at any offset, so only the changed index
  bytes need sending. That costs nothing in firmware: an app-side change to `UnicornPixels.write()`.
- **The palette is only rewritten when it changes.** Today all 45 bytes are sent every frame.

### Badge-side encoding cost

Building 360 bytes a frame in MicroPython is about 1–3 ms per 100 LEDs (*estimate*). If measurements show
it matters, use a `@micropython.viper` packer, and make the frame buffers once (no garbage per frame).

### Outside our control

If the badge firmware ever let apps set the clock (the mux and devices are rated for 400 kHz), every
figure above would be about 3× better. That needs an upstream change to `emfcamp/badge-2024-software`.

---

## 4. Recommendation

1. **Measure first** (section 5). The ceilings above leave out Python time and other bus traffic.
2. **App only, now:** F4's dirty ranges and only sending the palette when it changes. This speeds up
   today's 4-bit path with no firmware change.
3. **Firmware v3:**
   - **F1**, with RGB565 as the default: about 160 LEDs at full-ish colour. RGB888 when the strip is 105
     LEDs or fewer.
   - **F3** for long strips.
   - The capability register (`REG_CAPS` 0x0D), so the app can tell which modes the hexpansion
     supports. The version is already there from firmware 2.1: `FW_MAJOR` 0x0E, `FW_MINOR` 0x0F.
4. **App:** `UnicornPixels` picks the mode by strip length and what the firmware reports:

   | Strip | Mode |
   |-------|------|
   | ≤ ~105 LEDs | RGB888 frame buffer |
   | ≤ ~160 | RGB565 |
   | ≤ ~210 | RGB444 |
   | ≤ 352 | 4-bit palette (today's path) |

   On top of the per-pixel mode, `leds.segment(...)` uses F3 for any length.
5. Drop F2.

---

## 5. Measurements to make on the badge

| # | What | How | Decides |
|---|------|-----|---------|
| M1 | Time of one `writeto_mem` for 1, 32, 64, 128, 200, 256 bytes | `time.ticks_us()` round the call, 100 runs each, Unicorn idle (pattern off) | Real bytes/s and the per-call cost (Python + mux) |
| M2 | Same, while a pattern animates and with Direct mode on | as M1 | Cost of clock stretching while the strip is sent |
| M3 | Button and IMU latency during a 200 B and a 700 B write | Press a button during a loop of writes and log the event time; or read the IMU in a second task | The bus-fairness cap (200 B?) |
| M4 | `UnicornPixels.write()` total for 64 / 176 / 352 LEDs, rainbow | the capability branch on a badge | Where time goes today: encode vs bus vs strip |
| M5 | ATtiny RAM with an FB build | `avr-size` on the build (`.data + .bss`), plus a stack check (fill pattern) | How big F1's buffer can be |
| M6 | The LED part fitted to J4 strips (WS2812, WS2812B-V5, SK6812?) | datasheet or marking | Confirms F2 is out (or not) |

M1–M4 need the badge with the hexpansion. M5 needs only the toolchain.

---

## 6. Work order

**Status 2026-12-16:** steps 3–5 done as firmware 3.0 (hexpansion `fw-v3-framebuffer`) and the
app's frame buffer path: 352-byte buffer from 0x20 overlaying the palette, index buffer and
pattern scratch (M5: 416 of 512 B RAM, 39 B of stack never touched on the chip), data port at
0x19, `CTRL_SHOW`, CAPS at 0x0D. No gamma tables (channels are stretched linearly). Measured
(M4): 117 LEDs RGB888 27.9 ms, 176 RGB565 36.2 ms, 234 RGB444 33.6 ms per `write()`. Steps 2
(dirty ranges) and 6–7 (segments) not done.

| Step | Repo | Work | Done when |
|------|------|------|-----------|
| 1 | app | Measurement script for M1–M4 (`tests/badge_i2c_bench.py`, run with mpremote) | numbers recorded in this plan |
| 2 | app | F4: dirty-range index writes; palette only when changed | a still frame costs no bus time; one changed LED costs about 1 byte |
| 3 | hexpansion | v3 groundwork: `REG_CAPS` (0x0D; version done in 2.1), `CTRL_SHOW`, union the pattern state with a buffer | old app still works; `test_registers.py` passes |
| 4 | hexpansion | F1: data port + 16-bit pointer, formats 888/565/444, gamma tables | a 160-LED RGB565 gradient shows with no banding |
| 5 | app | `UnicornPixels` FB modes, chunked writes ≤ 200 B, mode picked by length and CAPS | rainbow on 160 LEDs at the measured fps |
| 6 | hexpansion | F3: segment renderer | 1000-LED gradient at strip-limited fps |
| 7 | app | `leds.segment()` helper and README | — |

Each firmware step keeps the existing modes and register addresses working, so today's app and the
capability branch keep working on new firmware.
