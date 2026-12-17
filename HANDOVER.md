# Space Unicorn: hand-over

Last updated 2026-12-17 (late). Where the Space Unicorn work stands across its three repos, what is on the
hardware, and what comes next.

## Repos

| Repo | Branch | State |
|------|--------|-------|
| [Corteil/tildagon-space-unicorn](https://github.com/Corteil/tildagon-space-unicorn) (this one, the badge app) | `main` `f2561f7` | PRs #1–#4 merged. Unreleased. |
| [Corteil/tildagon-space-unicorn-hexpansion](https://github.com/Corteil/tildagon-space-unicorn-hexpansion) (ATtiny firmware + PCB) | `master` `7f12957` | PRs #2–#4 merged: firmware 3.0. Unreleased. |
| [Corteil/usi_i2c_slave](https://github.com/Corteil/usi_i2c_slave) (the firmware's `i2c/` submodule, a fork) | `space-unicorn-v3` `4999fbd` | The firmware points at this branch: **keep it**. `space-unicorn-v2` is the 2.x one. |
| [Corteil/tildagon-SWD-Probe](https://github.com/Corteil/tildagon-SWD-Probe) (SWD Programmer badge app; local folder `~/Code/swd_hexpansion`) | `main` | Plan for an AVR ISP mode (below), PR #1 open. |
| [Corteil/Pin_Tester](https://github.com/Corteil/Pin_Tester) (badge app) | `main` `d8ffd05`, **v1.2.0 released** | Handy for checking the ISP lead: drive or read the proto board's pins. |

**Open pull requests (docs and plans only, not merged):** this hand-over (#5 here), the I²C
bootloader plan (tildagon-space-unicorn-hexpansion #5), the AVR ISP plan (tildagon-SWD-Probe #1).

**The release is on hold** (Brian). When it happens: bump `metadata.json` to "2" and `tildagon.toml`
to "1"; an app store release with `.mpy` files (as Ace Commander does); a registry PR to
`emfcamp/hexpansion-firmwares` (0x1969/0x5355) with `app.py` + `USE_MPY` (the registry still has
the **v1** app, and the badge's Hexpansions → Update firmware would put that back on a board); a
firmware 3.0 GitHub release with `main.hex`.

## What was built (2026-12-16/17)

| Firmware | Adds | App side |
|----------|------|----------|
| 2.1 | Version registers `FW_MAJOR`/`FW_MINOR` (0x0E/0x0F) | Firmware tile, start-up notice for unknown firmware |
| 2.2 | `LED_TYPE` (0x0B): colour order + RGBW, kept in EEPROM byte 65, survives RST and power-off | LED Type tile: Order, Type, Test, Set colours (the X-mass lights' method) |
| 3.0 | 352-byte full-colour frame buffer through a data port (0x16–0x1C), `CAPS` (0x0D), `CTRL_FB_EN`/`CTRL_SHOW`, `STACK_FREE` | `UnicornPixels` uses it automatically: RGB888 ≤ 117 LEDs, RGB565 ≤ 176, RGB444 ≤ 234, else 16 colours |

Also in the app: the NeoPixel capability (other apps draw on the strip), the **Ring** output (badge
ring mirrored onto the strip, gain ×1 default, kept in badge settings), and a test consumer app in
`tools/led_test_app/`.

Old chip images, read off the dev board before each flash, are in the firmware repo's
`firmware-old/` (2.0, 2.1, 2.2).

## On the hardware

- **Dev badge 7c4fad, port 1:** Space Unicorn with **firmware 3.0**; EEPROM app = `main` build
  (`app.mpy` 27,402 B, `-O3`, 6 blocks free). 8-LED strip; N_LEDS = 8 and Rainbow saved in the
  ATtiny's EEPROM; LED type GRB. Badge settings: Output Ring (`space_unicorn_ring`), gain ×1.
- `tools/led_test_app` installed at `/apps/unicorn_led_test/`.
- The Atmel-ICE is on the Space Unicorn's ISP header J2.

## Tests

| What | How | Last result |
|------|-----|-------------|
| App (PC) | `python3 tests/test_neopixels.py` | 59 pass |
| Firmware registers (badge) | `mpremote run test_registers.py` in the firmware repo (finds the port, puts settings back) | 164 pass on 3.0 |
| Pixel formats (PC) | `gcc -I. -Wall -o /tmp/t tests/test_fb.c && /tmp/t` | 1,211 checks |
| Colour orders (PC) | `gcc -I. -Wall -o /tmp/t tests/test_led_type.c && /tmp/t` | 50 checks |

## Things to know

- **Flashing the ATtiny in a badge:** the ISP pins are the I²C pins, so the badge's own I²C traffic
  corrupts the write (verify fails at a random byte). Hold the badge in the REPL while flashing:
  `mpremote connect PORT exec "import time; time.sleep(90)"` in the background, then `avrdude`, then
  reset the badge.
- **Flashing erases the ATtiny's EEPROM** (EESAVE is off): put N_LEDS and the fallback back and SAVE
  afterwards.
- **`mpremote ... exec/run` stops the badge OS** and leaves it at the REPL; the screen looks frozen.
  Reset the badge after any REPL check.
- The badge's own firmware updates never touch the Space Unicorn; its EEPROM app changes only by hand
  (USB) or the Hexpansions menu (from the registry). The ATtiny can only be flashed over ISP today.
- The EEPROM is tight: 6 blocks (3 KB) free. Delete `app.mpy` before copying a new one.
- `@micropython.native` must be written literally (mpy-cross ignores an alias), and needs
  `-march=xtensawin`. The frame buffer packer is plain bytecode on purpose (native cost 1.4 KB,
  saved little).
- The firmware's RAM is 416 of 512 B; the stack has 96 B and the chip reported 39 B never touched.
  Watch `STACK_FREE` (0x1C) after any firmware change.

## Next

0. Merge the three open pull requests above when happy with them.

1. **AVR ISP mode for the SWD Programmer**, `~/Code/swd_hexpansion/plans/AVR_ISP.md`. Brian is
   making the lead (2×3 socket for J2) on 2026-12-18. The proto board's header (pinout confirmed):
   1 GND, 2 HS_F, 3 HS_G, 4 GND, 5 3V3, 6 SCL, 7 SDA, 8 HS_H, 9 HS_I, 10 GND. Lead: HS_F → J2-3 SCK,
   HS_G → J2-4 MOSI, HS_H → J2-5 RESET, HS_I → J2-1 MISO, 3V3 → J2-2, GND → J2-6; **never SCL/SDA**.
   The Space Unicorn comes out of its slot while flashing. The proto's LEDs: green = chip held in
   programming mode, blue = writing (don't unplug), white = traffic; done = green ×3, failed = all
   fast. Before using the lead, Pin Tester (port of the proto board, OUTPUT and INPUT on each pin) can
   check every wire reaches the right J2 pin. **First step is read-only:** signature
   `1E 93 0B` and fuses E2/DF/FF, compared with `avrdude`.
2. **I²C bootloader**, the firmware repo's `plans/I2C_BOOTLOADER.md`: one ISP install per board
   (the ISP mode does it, step 4b: `full.hex` + EFUSE FE), then updates through the slot at I²C
   address 0x41; can't be bricked (CRC, page 0 last, button rescue). Firmware files: the SD card
   when fitted, else a folder in the app (both plans).
3. **The release** (above), when Brian takes it off hold.
4. Later, from `plans/I2C_THROUGHPUT.md`: dirty-range writes (step 2) and gradient segments for long
   strips (steps 6–7).
