"""
Space Unicorn — Tildagon control app (v2).

Tile-based controller for the EMF26 Space Unicorn hexpansion: an ATtiny85 I2C
slave (address 0x40) driving WS2812 NeoPixels with buffer-free streaming firmware.
Supports 16-colour user palette, adjustable LED count, matrix editing, joystick
and keyboard input, and EEPROM-backed fallback pattern.

Targets Tildagon OS v2 (hexpansion app discovery / event bus).

Licence: MIT
"""
import app
import time
import math

import neopixel
import micropython   # @micropython.native on _pack_grouped(): build with -march=xtensawin
from machine import I2C
from events.input import Buttons, BUTTON_TYPES
from tildagonos import tildagonos
import settings
from system.eventbus import eventbus
from system.hexpansion.events import HexpansionMountedEvent, HexpansionUnmountedEvent
from system.patterndisplay.events import PatternDisable, PatternEnable
from system.scheduler.events import (
    RequestForegroundPushEvent,
    RequestForegroundPopEvent,
    RequestStopAppEvent,
)

try:
    from system.hexpansion.events import HexpansionAppLauncherAddEvent
    HAS_LAUNCHER_ADD = True
except ImportError:
    HAS_LAUNCHER_ADD = False

# Joystick hexpansion — optional, degrade gracefully when absent
try:
    from events.joystick import JOYSTICK_BUTTON_TYPES as _JOY
    HAS_JOYSTICK = True
except ImportError:
    HAS_JOYSTICK = False

# Keyboard keys with System parents (UP/DOWN/LEFT/RIGHT/ENTER/ESCAPE) already
# match BUTTON_TYPES queries automatically via the parent-button mechanism, so
# no extra handling is needed for keyboard navigation.

# ---------------------------------------------------------------------------
# I2C address
# ---------------------------------------------------------------------------

ADDR = 0x40

# ---------------------------------------------------------------------------
# Register map — firmware v2 (clean redesign, incompatible with v1)
# ---------------------------------------------------------------------------

REG_CTRL        = 0x00   # bit0=RST  bit2=PAT_EN  bit3=IDX_EN  bit4=SAVE  (bit1 reserved)
REG_PATTERN     = 0x01   # 0-10
REG_SPEED       = 0x02   # ticks/frame  1=fast  255=slow
REG_FALLBACK    = 0x03   # pattern ID loaded from EEPROM on boot / inactivity
REG_N_LEDS_LO   = 0x04   # low byte  } 16-bit LED count
REG_N_LEDS_HI   = 0x05   # high byte }
REG_N_COLS      = 0x06   # matrix columns (0 treated as 8)
REG_IDLE_TO     = 0x07   # inactivity timeout in seconds (0 = disabled)
REG_PARAM1      = 0x08   # pattern-specific parameter
REG_PARAM2      = 0x09   # pattern-specific parameter (e.g. rainbow hue step)
REG_PAL_SEL     = 0x0A   # 0 = user 16-colour, 1-7 = predefined palette
REG_LED_TYPE    = 0x0B   # colour order + RGBW (firmware 2.2+), kept by the ATtiny

REG_GLB_G       = 0x10   # primary colour — WS2812 G/R/B wire order
REG_GLB_R       = 0x11
REG_GLB_B       = 0x12
REG_SEC_G       = 0x13   # secondary colour
REG_SEC_R       = 0x14
REG_SEC_B       = 0x15

PAL_BASE        = 0x20   # 16-colour user palette: 16 × 3 bytes (G, R, B each)
IDX_BASE        = 0x50   # 4-bit packed index buffer: 176 bytes = 352 LEDs

REG_FW_MAJOR    = 0x0E   # firmware version, read-only (firmware 2.1+;
REG_FW_MINOR    = 0x0F   # 2.0 and older have no marker and read 0x00 here)
FW_MAJORS_OK    = (2, 3) # firmware 3.x keeps the 2.x register map and adds to it

# Frame buffer (firmware 3.0+): full-colour pixels written through a data
# port. It overlays the palette and index buffer, so those are written back
# when the pixels stop (_px_restore / leaving Ring).
REG_CAPS        = 0x0D   # read-only: bit 0 LED_TYPE, bit 1 frame buffer
CAPS_FB         = 0x02
REG_FB_FMT      = 0x16   # FB_RGB888 / 565 / 444
REG_FB_PTR_LO   = 0x17   # byte offset; FB_DATA (0x19) writes fb[ptr++]
REG_FB_SIZE_LO  = 0x1A   # read-only: buffer bytes (352)
FB_RGB888, FB_RGB565, FB_RGB444 = 0, 1, 2
FB_FORMAT_NAMES = ("RGB888", "RGB565", "RGB444")
FB_CHUNK        = 197    # pixel bytes per write: about 200 B, 14 ms of shared bus

# LED colour types (REG_LED_TYPE): bits 0-2 = the order the strip reads its
# colour bytes in, bit 3 = RGBW (a fourth, white byte). The firmware does the
# reordering, so colours everywhere else stay R, G, B.
LED_ORDERS     = ("GRB", "RGB", "BRG", "RBG", "GBR", "BGR")   # 0 = GRB (WS2812)
LED_RGBW       = 0x08
LED_TYPE_FW    = (2, 2)  # first firmware with REG_LED_TYPE
TEST_COLOURS   = (("Red", (255, 0, 0)), ("Green", (0, 255, 0)),
                  ("Blue", (0, 0, 255)), ("White", (255, 255, 255)))


def led_type_name(t):
    """'GRB', 'RGBW' (RGB order + white) ..."""
    o = t & 7
    return (LED_ORDERS[o] if o < len(LED_ORDERS) else "GRB") + ("W" if t & LED_RGBW else "")


def colour_test_colour(order, step):
    """Which colour (0 = R, 1 = G, 2 = B) to light so that, with the strip
    set to `order`, wire byte `step` is the one that comes on: the X-mass
    lights' "Set colours" method."""
    return "RGB".index(order[step])


def order_from_answers(seen):
    """Two answers (the colours seen for wire bytes 1 and 2, e.g. "BR") ->
    the strip's order ("BRG"); the third byte is the colour left over."""
    return seen + [c for c in "RGB" if c not in seen][0]

CTRL_RST        = 0x01
CTRL_PAT_EN     = 0x04
CTRL_IDX_EN     = 0x08
CTRL_SAVE       = 0x10   # write to trigger EEPROM save; firmware clears it
CTRL_FB_EN      = 0x20   # show the frame buffer (3.0+)
CTRL_SHOW       = 0x40   # FB mode: send the frame now; firmware clears it

IDX_MAX_LEDS    = 352    # 176 index bytes x 2 LEDs per byte

# ---------------------------------------------------------------------------
# Patterns, palettes, output modes
# ---------------------------------------------------------------------------

PATTERNS = {
    0:  "Off",          1:  "Solid",       2:  "Chase",
    3:  "Blink",        4:  "Alternate",   5:  "Wipe",
    6:  "Twinkle",      7:  "Rainbow",     8:  "Rainbow Mtx",
    9:  "Retro Blink",  10: "Larson",
}
N_PATTERNS = len(PATTERNS)

# PARAM1/PARAM2/N_COLS are single shared registers, so without this each
# pattern would inherit whatever value another pattern last left behind
# (e.g. Rainbow Mtx's wiring reading back as Zigzag because Larson's tail was
# last set to 1). Keyed by pattern ID; only lists the attrs that pattern uses.
PATTERN_PARAM_DEFAULTS = {
    2:  {"param1": 1},                # Chase: tail
    6:  {"param1": 1},                # Twinkle: density
    7:  {"param2": 5},                # Rainbow: hue step
    8:  {"param1": 0, "n_cols": 8},   # Rainbow Mtx: wiring (0=Row), columns
    9:  {"param1": 1},                # Retro Blink: flips
    10: {"param1": 1},                # Larson: tail
}

PALETTES = {
    0: "User",    1: "Fire",     2: "Ocean",
    3: "Forest",  4: "Party",    5: "Mono White",
    6: "Rainbow", 7: "Heat",
}
N_PALETTES = len(PALETTES)

OUT_PATTERN = 0
OUT_SOLID   = 1
OUT_OFF     = 2
OUT_DIRECT  = 3   # index buffer mode (CTRL_IDX_EN)
OUT_RING    = 4   # the badge's LED ring copied onto the strip (Direct mode)
OUTPUT_NAMES = ("Pattern", "Solid", "Off", "Direct", "Ring")

# Ring mirror: copies badge LEDs 1-12 onto the strip, stretched or sampled to
# its length. The ring is usually dimmed by the "pattern_brightness" setting
# (0.1 by default), so the mirror has a gain; Auto undoes that dimming.
MIRROR_MS     = 50                     # at most 20 frames a second
MIRROR_GAINS  = (0, 1, 2, 5, 10)       # 0 = Auto (1 / pattern_brightness)
MIRROR_GAIN_DEFAULT = 1                # x1: bright enough on a strip (Brian)
SET_RING      = "space_unicorn_ring"   # badge settings: Ring output on
SET_GAIN      = "space_unicorn_gain"   # badge settings: index into MIRROR_GAINS

USER_PRIM = (255, 255, 255)   # default white foreground
USER_SEC  = (0,   0,   0)     # default black background

N_PAL_ENTRIES = 16

# Default 16-colour user palette stored as (R, G, B)
_DEFAULT_PALETTE = [
    (255, 255, 255),  # 0  white  — primary alias
    (  0,   0,   0),  # 1  black  — secondary alias
    (255,   0,   0),  # 2  red
    (  0, 255,   0),  # 3  green
    (  0,   0, 255),  # 4  blue
    (255, 255,   0),  # 5  yellow
    (  0, 255, 255),  # 6  cyan
    (255,   0, 255),  # 7  magenta
    (255, 128,   0),  # 8  orange
    (128,   0, 255),  # 9  purple
    (  0, 255, 128),  # 10 spring green
    (255,   0, 128),  # 11 rose
    ( 64,  64,  64),  # 12 dark grey
    (128, 128, 128),  # 13 mid grey
    (192, 192, 192),  # 14 light grey
    (255, 200, 100),  # 15 warm white
]

# Tile indices in the carousel — used for direct _goto() calls
TILE_OUTPUT   = 0
TILE_PATTERN  = 1
TILE_SETTINGS = 2
TILE_SPEED    = 3
TILE_LEDS     = 4
TILE_MATRIX   = 5
TILE_PAL_ED   = 6
TILE_COLOUR   = 7
TILE_PAL_PRE  = 8
TILE_MTX_ED   = 9
TILE_FALLBACK = 10
TILE_RESET    = 11
TILE_LED_TYPE = 12
TILE_FIRMWARE = 13

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

AUTOSAVE_MS   = 2000  # settings unchanged this long are saved to the ATtiny's EEPROM
SAVED_SHOW_MS = 2000  # how long "saved" stays on screen after a save
LONG_PRESS_MS = 500   # CONFIRM held at least this long counts as a long press

def clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def draw_bar(ctx, frac):
    """Horizontal progress bar in the tile's lower band."""
    w = 120
    x0 = -w / 2
    y = 38
    ctx.line_width = 6
    ctx.rgb(0.25, 0.27, 0.32)
    ctx.begin_path()
    ctx.move_to(x0, y).line_to(x0 + w, y).stroke()
    ctx.rgb(0.0, 0.8, 0.55)
    ctx.begin_path()
    ctx.move_to(x0, y).line_to(x0 + w * max(0.0, min(1.0, frac)), y).stroke()


def f(v):
    """Convert 0-255 to 0.0-1.0."""
    return v / 255.0


# ---------------------------------------------------------------------------
# NeoPixel capability: the strip as a neopixel-shaped object
# ---------------------------------------------------------------------------
#
# Other apps find this app with
#   get_running_apps_by_capability(
#       "https://tildagon.badge.emfcamp.org/capabilities/registry/neopixels/")
# and then follow the contract in the badge docs (capabilities/registry/
# neopixels.md and merged_neopixels.md): set `led_owner` to themselves, draw
# through `leds`, set `led_owner` back to None when done.
#
# The strip is on the ATtiny, not on an HS pin, so `UnicornPixels` keeps the
# colours on the badge and write() sends a frame over I2C into the firmware's
# Direct mode: up to 15 colours (palette slots 1-15) plus the 4-bit index
# buffer, in one transaction. A frame with 15 colours or fewer (black is free:
# index 0 is off) is shown exactly; with more, colours are grouped and each
# group shown as its average colour.

N_PX_COLOURS = 15   # palette slots 1-15; slot 0 is never shown (index 0 = off)


def _channel(x):
    """A colour channel from a consumer: int 0-255, or a float as a fraction
    of full (the capability docs' examples use floats such as 0.4)."""
    if isinstance(x, float):
        x = int(x * 255)
    return 0 if x < 0 else (255 if x > 255 else x)


def _nearest(key, pal):
    """1-based index of the palette colour nearest to key (0xRRGGBB)."""
    r = key >> 16
    g = (key >> 8) & 0xFF
    b = key & 0xFF
    best = 1
    best_d = 0x7FFFFFFF
    for i, p in enumerate(pal):
        dr = r - (p >> 16)
        dg = g - ((p >> 8) & 0xFF)
        db = b - (p & 0xFF)
        d = dr * dr + dg * dg + db * db
        if d < best_d:
            best_d = d
            best = i + 1
    return best


class UnicornPixels:
    """The Space Unicorn's strip, shaped like neopixel.NeoPixel: n, len(),
    [i] = (r, g, b), [i], fill(), write(). Colours are kept here in R, G, B
    order; write() sends the frame to the hexpansion (see above).

    `brightness` (0.0-1.0) scales the whole frame, as a power limit when the
    strip runs from the badge's 3V3."""

    def __init__(self, a, n):
        self.a = a                  # the SpaceUnicornApp that owns the I2C link
        self.brightness = 1.0
        self.n = 0
        self.buf = bytearray(0)
        # Palette slots 1-15 (45 bytes) then the index buffer, contiguous from
        # 0x23 to 0xFF so one write carries the whole frame.
        self._out = bytearray(3 * N_PX_COLOURS + IDX_MAX_LEDS // 2)
        self._zeros = bytes(IDX_MAX_LEDS // 2)
        # Scratch space for pack(), made once so a frame allocates (almost)
        # nothing: the palette, and per colour group (top two bits of R, G, B:
        # 64 groups) the pixel count, channel sums, first-seen order and the
        # palette slot it got.
        self._pal = []
        self._gn = [0] * 64
        self._gr = [0] * 64
        self._gg = [0] * 64
        self._gb = [0] * 64
        self._gslot = bytearray(64)
        self._gorder = []
        self._bri_src = None
        self._bri = 256
        # Frame buffer path (firmware 3.0+): 3 header bytes (format, pointer)
        # then the pixels, so each write can start with its own header.
        self._fb = None
        self._was_fb = False        # the last frame went to the frame buffer
        self.resize(n)

    def resize(self, n):
        n = clamp(n, 1, IDX_MAX_LEDS)
        if n != self.n:
            old = self.buf
            self.buf = bytearray(3 * n)
            k = min(len(old), len(self.buf))
            self.buf[:k] = old[:k]
            self.n = n

    def __len__(self):
        return self.n

    def __setitem__(self, i, v):
        if i < 0:
            i += self.n
        if i < 0 or i >= self.n:
            raise IndexError("pixel index out of range")
        j = 3 * i
        self.buf[j]     = _channel(v[0])
        self.buf[j + 1] = _channel(v[1])
        self.buf[j + 2] = _channel(v[2])

    def __getitem__(self, i):
        if i < 0:
            i += self.n
        if i < 0 or i >= self.n:
            raise IndexError("pixel index out of range")
        j = 3 * i
        return (self.buf[j], self.buf[j + 1], self.buf[j + 2])

    def fill(self, v):
        r = _channel(v[0])
        g = _channel(v[1])
        b = _channel(v[2])
        buf = self.buf
        for j in range(0, 3 * self.n, 3):
            buf[j] = r
            buf[j + 1] = g
            buf[j + 2] = b

    def pack(self):
        """Fill the output buffer for the current frame; returns its length.

        Palette (slots 1-15) then the 4-bit index of every pixel; black is
        index 0 (off). With 15 colours or fewer the palette is exact, in the
        order the colours first appear. With more, the colours are grouped by
        the top two bits of each channel (64 groups); the 15 groups with most
        pixels are kept (ties: the group seen first), each shown as the
        average of its pixels, and a pixel in a group that wasn't kept gets
        the nearest kept colour. Whole numbers only, no dicts or sorting
        with a key, so a frame allocates next to nothing."""
        n = self.n
        buf = self.buf
        out = self._out
        base = 3 * N_PX_COLOURS
        nbytes = (n + 1) // 2
        mv = memoryview(out)
        zeros = memoryview(self._zeros)
        mv[base:base + nbytes] = zeros[:nbytes]
        pal = self._pal
        del pal[:]

        # Pass 1: exact palette, indices written as we go. Stops at a 16th
        # colour.
        exact = True
        last_key = -1
        last_idx = 0
        for i in range(n):
            j = 3 * i
            key = (buf[j] << 16) | (buf[j + 1] << 8) | buf[j + 2]
            if not key:
                continue
            if key != last_key:
                if key in pal:
                    last_idx = pal.index(key) + 1
                elif len(pal) < N_PX_COLOURS:
                    pal.append(key)
                    last_idx = len(pal)
                else:
                    exact = False
                    break
                last_key = key
            k = base + (i >> 1)
            if i & 1:
                out[k] |= last_idx << 4
            else:
                out[k] |= last_idx

        if not exact:
            self._pack_grouped(n, buf, out, base, nbytes, mv, zeros, pal)

        # Palette bytes in wire order G, R, B, scaled by the brightness
        bri = self._bright()
        np_ = len(pal)
        for i in range(N_PX_COLOURS):
            p = pal[i] if i < np_ else 0
            j = 3 * i
            out[j]     = (((p >> 8) & 0xFF) * bri) >> 8
            out[j + 1] = ((p >> 16) * bri) >> 8
            out[j + 2] = ((p & 0xFF) * bri) >> 8
        return base + nbytes

    # Native code only here, the many-colour path (the slow one): native
    # pack() too saved ~4 ms at 352 LEDs but cost 1.5 KB of the 32 KB EEPROM.
    @micropython.native
    def _pack_grouped(self, n, buf, out, base, nbytes, mv, zeros, pal):
        """pack() for a frame with more than 15 colours (see pack())."""
        gn = self._gn
        gr = self._gr
        gg = self._gg
        gb = self._gb
        gslot = self._gslot
        order = self._gorder
        for g in range(64):
            gn[g] = 0
            gr[g] = 0
            gg[g] = 0
            gb[g] = 0
            gslot[g] = 0
        del order[:]

        # Count pixels and sum channels per group, noting first-seen order
        for i in range(n):
            j = 3 * i
            r = buf[j]
            g = buf[j + 1]
            b = buf[j + 2]
            if not (r | g | b):
                continue
            gk = ((r >> 6) << 4) | ((g >> 6) << 2) | (b >> 6)
            if not gn[gk]:
                order.append(gk)
            gn[gk] += 1
            gr[gk] += r
            gg[gk] += g
            gb[gk] += b

        # Most pixels first; ties keep first-seen order (rank packs the count
        # above 127 - position, so a plain descending sort of ints does it)
        rank = [(gn[gk] << 7) | (127 - pos) for pos, gk in enumerate(order)]
        rank.sort(reverse=True)
        del pal[:]
        for i in range(min(N_PX_COLOURS, len(rank))):
            gk = order[127 - (rank[i] & 127)]
            c = gn[gk]
            pal.append(((gr[gk] // c) << 16) | ((gg[gk] // c) << 8) | (gb[gk] // c))
            gslot[gk] = i + 1

        # Indices: the pixel's group slot, else the nearest kept colour
        mv[base:base + nbytes] = zeros[:nbytes]
        near = None
        for i in range(n):
            j = 3 * i
            r = buf[j]
            g = buf[j + 1]
            b = buf[j + 2]
            if not (r | g | b):
                continue
            idx = gslot[((r >> 6) << 4) | ((g >> 6) << 2) | (b >> 6)]
            if not idx:
                key = (r << 16) | (g << 8) | b
                if near is None:
                    near = {}
                idx = near.get(key, 0)
                if not idx:
                    idx = _nearest(key, pal)
                    near[key] = idx
            k = base + (i >> 1)
            if i & 1:
                out[k] |= idx << 4
            else:
                out[k] |= idx

    def fb_format(self):
        """The frame buffer format for this strip, or None for the 16-colour
        path: full RGB888 if it fits, else RGB565, else RGB444."""
        size = self.a._host.fb_size
        n = self.n
        if not size:
            return None
        if 3 * n <= size:
            return FB_RGB888
        if 2 * n <= size:
            return FB_RGB565
        if (3 * n + 1) // 2 <= size:
            return FB_RGB444
        return None

    def _bright(self):
        bv = self.brightness
        if bv is not self._bri_src:
            self._bri_src = bv
            self._bri = int(clamp(bv, 0.0, 1.0) * 256)
        return self._bri

    def pack_fb(self, fmt):
        """Fill self._fb: format, pointer 0, then the pixels in fmt, scaled
        by the brightness. Returns the number of pixel bytes."""
        n = self.n
        if self._fb is None or len(self._fb) < 3 + 3 * n:
            self._fb = bytearray(3 + 3 * n)
        out = self._fb
        out[0] = fmt
        out[1] = 0
        out[2] = 0
        return self._pack_fb(fmt, n, self.buf, out, self._bright())

    # Plain bytecode: native saved little (the bus is ~24 ms of a 28 ms
    # 117-LED frame) and cost 1.4 KB of the EEPROM.
    def _pack_fb(self, fmt, n, buf, out, bri):
        if fmt == 0:                                    # RGB888
            if bri >= 256:
                out[3:3 + 3 * n] = buf[:3 * n]
            else:
                for j in range(3 * n):
                    out[3 + j] = (buf[j] * bri) >> 8
            return 3 * n
        if fmt == 1:                                    # RGB565, high byte first
            k = 3
            for i in range(n):
                j = 3 * i
                r = (buf[j] * bri) >> 8
                g = (buf[j + 1] * bri) >> 8
                b = (buf[j + 2] * bri) >> 8
                if r > 255:
                    r = 255
                if g > 255:
                    g = 255
                if b > 255:
                    b = 255
                out[k] = (r & 0xF8) | (g >> 5)
                out[k + 1] = ((g << 3) & 0xE0) | (b >> 3)
                k += 2
            return 2 * n
        k = 3                                           # RGB444: 2 LEDs in 3 bytes
        for i in range(n):
            j = 3 * i
            r = (buf[j] * bri) >> 8
            g = (buf[j + 1] * bri) >> 8
            b = (buf[j + 2] * bri) >> 8
            if r > 255:
                r = 255
            if g > 255:
                g = 255
            if b > 255:
                b = 255
            if i & 1:
                out[k + 1] = (out[k + 1] & 0xF0) | (r >> 4)
                out[k + 2] = (g & 0xF0) | (b >> 4)
                k += 3
            else:
                out[k] = (r & 0xF0) | (g >> 4)
                out[k + 1] = b & 0xF0
        return (3 * n + 1) // 2

    def write(self):
        a = self.a
        if not a.connected or a.i2c is None:
            return                  # unplugged: drop the frame quietly
        fmt = self.fb_format()
        if fmt is not None:
            self._write_fb(fmt)
            return
        length = self.pack()
        if not a._px_take(CTRL_IDX_EN):
            return
        try:
            a.i2c.writeto_mem(ADDR, PAL_BASE + 3, memoryview(self._out)[:length])
            if self._was_fb:        # the strip grew past the frame buffer
                a.i2c.writeto_mem(ADDR, REG_CTRL, bytes((CTRL_IDX_EN,)))
                self._was_fb = False
        except Exception:
            a.connected = False

    def _write_fb(self, fmt):
        """Full colour: the pixels in writes of up to FB_CHUNK bytes, each
        starting with the pointer, then CTRL_SHOW sends the whole frame."""
        a = self.a
        length = self.pack_fb(fmt)
        if not a._px_take(None):
            return
        out = self._fb
        mv = memoryview(out)
        i2c = a.i2c
        try:
            # First write from REG_FB_FMT: format, pointer 0, pixels (the
            # register after the pointer is the data port)
            first = min(length, FB_CHUNK)
            i2c.writeto_mem(ADDR, REG_FB_FMT, mv[:3 + first])
            s = first
            while s < length:
                # The pointer goes in the two bytes before this chunk, which
                # were sent already
                e = min(length, s + FB_CHUNK)
                out[1 + s] = s & 0xFF
                out[2 + s] = s >> 8
                i2c.writeto_mem(ADDR, REG_FB_PTR_LO, mv[1 + s:3 + e])
                s = e
            i2c.writeto_mem(ADDR, REG_CTRL, bytes((CTRL_FB_EN | CTRL_SHOW,)))
            self._was_fb = True
        except Exception:
            a.connected = False


# ---------------------------------------------------------------------------
# Tile base class
# ---------------------------------------------------------------------------

class Tile:
    """One carousel screen. Subclasses override value/up/down/confirm/hints."""

    title = "Tile"
    value_font_size = 30
    draw_value = True   # False = tile renders its own value in draw_extra

    def __init__(self, a):
        self.a = a   # SpaceUnicornApp back-reference

    def value(self):         return ""
    def value_colour(self):  return (1, 1, 1)
    def up(self):            pass
    def down(self):          pass
    def confirm(self):       pass
    def hint(self):          return "▲▼ change"
    def on_enter(self):      pass
    def on_leave(self):      pass
    def draw_extra(self, ctx): pass

    # Return True to consume LEFT/RIGHT and skip carousel navigation
    def left(self):          return False
    def right(self):         return False

    # Return True to consume CANCEL and suppress the app-level minimise/quit
    def cancel(self):        return False

    # Called on a long press of CONFIRM/OK (a short press calls confirm())
    def long_confirm(self):  pass

    # Called on a long press of CANCEL/F (a short press calls cancel())
    def long_cancel(self):   pass

    # Return False to hide the carousel navigation dots for this tile/state
    def show_dots(self):     return True


# ---------------------------------------------------------------------------
# Output tile
# ---------------------------------------------------------------------------

class OutputTile(Tile):
    title = "Output"

    def value(self):
        return OUTPUT_NAMES[self.a.output]

    def up(self):
        self.a.output = (self.a.output - 1) % len(OUTPUT_NAMES)
        self.a.apply_output()

    def down(self):
        self.a.output = (self.a.output + 1) % len(OUTPUT_NAMES)
        self.a.apply_output()


# ---------------------------------------------------------------------------
# Pattern tile
# ---------------------------------------------------------------------------

class PatternTile(Tile):
    title = "Pattern"

    def _active(self):
        return self.a.output == OUT_PATTERN

    def value(self):
        return PATTERNS[self.a.pattern] if self._active() else "n/a"

    def value_colour(self):
        return (1, 1, 1) if self._active() else (0.4, 0.42, 0.48)

    def up(self):
        if self._active():
            self.a.set_pattern((self.a.pattern - 1) % N_PATTERNS)

    def down(self):
        if self._active():
            self.a.set_pattern((self.a.pattern + 1) % N_PATTERNS)


# ---------------------------------------------------------------------------
# Speed tile
# ---------------------------------------------------------------------------

class SpeedTile(Tile):
    title = "Speed"
    STEP = 5

    def value(self):
        return str(256 - self.a.speed)   # inverted: higher UI value = faster

    def up(self):
        self._set(self.a.speed - self.STEP)   # fewer ticks = faster

    def down(self):
        self._set(self.a.speed + self.STEP)

    def _set(self, v):
        self.a.speed = clamp(v, 1, 255)
        self.a.write_reg(REG_SPEED, self.a.speed)

    def draw_extra(self, ctx):
        draw_bar(ctx, (256 - self.a.speed) / 255.0)


# ---------------------------------------------------------------------------
# LEDs tile
# ---------------------------------------------------------------------------

class LEDsTile(Tile):
    title = "LEDs"

    _STEPS = (1, 10, 50)   # tap vs held increments (single step here)

    def value(self):
        return str(self.a.n_leds)

    def up(self):
        self._set(self.a.n_leds + 1)

    def down(self):
        self._set(self.a.n_leds - 1)

    def _set(self, v):
        self.a.n_leds = clamp(v, 1, 1000)
        self.a.write_n_leds()
        self.a._leds_changed()

    def draw_extra(self, ctx):
        draw_bar(ctx, (self.a.n_leds - 1) / 999.0)

    def hint(self):
        return "▲▼ count  (1–1000)"


# ---------------------------------------------------------------------------
# Matrix tile  (columns / rows for Rainbow Mtx and matrix editor)
# ---------------------------------------------------------------------------

class MatrixTile(Tile):
    title = "Matrix"

    def value(self):
        nc = max(1, self.a.n_cols)
        nr = max(1, self.a.n_leds // nc)
        return "{}x{}".format(nc, nr)

    def up(self):
        self._set(self.a.n_cols + 1)

    def down(self):
        self._set(self.a.n_cols - 1)

    def _set(self, v):
        self.a.n_cols = clamp(v, 1, 64)
        self.a.write_reg(REG_N_COLS, self.a.n_cols)
        self.a._leds_changed()
        # Rainbow Mtx (pattern 8) is the only pattern that uses n_cols; keep
        # its cached setting in sync so switching to it later doesn't
        # overwrite what was just set here.
        self.a.pattern_params.setdefault(8, {})["n_cols"] = self.a.n_cols

    def hint(self):
        return "▲▼ columns"


# ---------------------------------------------------------------------------
# Palette editor tile
# ---------------------------------------------------------------------------

class PaletteEditorTile(Tile):
    """Shows 16 colour swatches; CONFIRM opens ColourTile for the selected slot."""

    title = "Palette Ed."

    def __init__(self, a):
        super().__init__(a)
        self.slot = 0

    def value(self):
        return "Slot {}".format(self.slot)

    def value_colour(self):
        r, g, b = self.a.palette_colours[self.slot]
        return (f(r), f(g), f(b))

    def up(self):
        self.slot = (self.slot + 1) % N_PAL_ENTRIES
        self._preview()

    def down(self):
        self.slot = (self.slot - 1) % N_PAL_ENTRIES
        self._preview()

    def _preview(self):
        if self.a._ring_owned:
            self.a.ring_preview_colour(self.a.palette_colours[self.slot])

    def confirm(self):
        self.a.tiles[TILE_COLOUR].slot = self.slot
        self.a._goto(TILE_COLOUR)

    def hint(self):
        return "▲▼ slot  OK=edit"

    def draw_extra(self, ctx):
        # 8 across x 2 rows of swatches
        cols, rows = 8, 2
        sw, sh, gap = 13, 16, 2
        x0 = -(cols * (sw + gap)) / 2 + gap
        y0 = 20
        ctx.save()
        for i in range(N_PAL_ENTRIES):
            col = i % cols
            row = i // cols
            x = x0 + col * (sw + gap)
            y = y0 + row * (sh + gap)
            r, g, b = self.a.palette_colours[i]
            ctx.rgb(f(r), f(g), f(b))
            ctx.rectangle(x, y, sw, sh).fill()
            if i == self.slot:
                ctx.line_width = 2
                ctx.rgb(0.0, 0.9, 0.6)
                ctx.rectangle(x - 1, y - 1, sw + 2, sh + 2).stroke()
        ctx.restore()


# ---------------------------------------------------------------------------
# Colour tile  (edits one user palette slot)
# ---------------------------------------------------------------------------

class ColourTile(Tile):
    """Edit R/G/B of a user palette slot. Slot is set by PaletteEditorTile."""

    CH_NAMES   = ("Red", "Green", "Blue")
    CH_COLOURS = ((1, 0.3, 0.3), (0.3, 1, 0.3), (0.4, 0.6, 1))

    def __init__(self, a):
        super().__init__(a)
        self.slot = 0
        self.ch   = 0

    @property
    def title(self):
        return "Colour {}".format(self.slot)

    def _col(self):
        return self.a.palette_colours[self.slot]

    def value(self):
        return "{} {}".format(self.CH_NAMES[self.ch], self._col()[self.ch])

    def value_colour(self):
        return self.CH_COLOURS[self.ch]

    def up(self):
        self._adjust(16)

    def down(self):
        self._adjust(-16)

    def _adjust(self, d):
        col = self._col()
        col[self.ch] = clamp(col[self.ch] + d, 0, 255)
        self.a.write_palette_slot(self.slot)
        if self.slot == 0:
            self.a.prim[:] = col
            self.a.write_primary()
        elif self.slot == 1:
            self.a.sec[:] = col
            self.a.write_secondary()
        if self.a._ring_owned:
            self.a.ring_preview_colour(col)

    def confirm(self):
        self.ch = (self.ch + 1) % 3

    def hint(self):
        return "OK channel  ▲▼ value"

    def draw_extra(self, ctx):
        r, g, b = self._col()
        self.a.draw_swatch(ctx, -18, 34, (r, g, b), None, w=36, h=20)


# ---------------------------------------------------------------------------
# Predefined palette tile
# ---------------------------------------------------------------------------

class PredefinedPaletteTile(Tile):
    title = "Preset Pal."

    def value(self):
        return PALETTES[self.a.pal_sel]

    def up(self):
        self.a.set_predefined_palette((self.a.pal_sel - 1) % N_PALETTES)

    def down(self):
        self.a.set_predefined_palette((self.a.pal_sel + 1) % N_PALETTES)

    def draw_extra(self, ctx):
        self.a.draw_swatch(ctx, -34, 36, tuple(self.a.palette_colours[0]), "P")
        self.a.draw_swatch(ctx,   4, 36, tuple(self.a.palette_colours[1]), "S")


# ---------------------------------------------------------------------------
# Matrix editor tile
# ---------------------------------------------------------------------------

class MatrixEditorTile(Tile):
    """Per-cell painter for the index buffer (Direct output mode).

    Three modes:
      preview — landing state. Shows the grid; LEFT/RIGHT navigate the carousel;
                short OK enters edit mode.
      edit    — cursor active. UP/DOWN/LEFT/RIGHT move it; short OK paints the
                cell with the current pen colour; a long hold of OK opens the
                pen picker; CANCEL (F) returns to preview.
      pen     — pick the pen colour. UP/DOWN cycle the 16 palette colours (shown
                as a border around the grid); a long hold of OK sets it and
                returns to edit; CANCEL (F) returns to edit unchanged.

    Unpainted cells (palette index 0) render blank so the grid reads as an empty
    canvas; the pen colour is drawn as a border around the edges.
    """

    value_font_size = 18
    draw_value = False     # drawn compactly at the top so the grid can fill the middle

    def __init__(self, a):
        super().__init__(a)
        self.cur_col = 0
        self.cur_row = 0
        self.pen     = 2          # palette index painted onto cells
        self.mode    = "preview"

    @property
    def title(self):
        # Blank in the pen picker so it shows nothing but the colour ring.
        return "" if self.mode == "pen" else "Matrix Ed."

    def on_enter(self):
        self.mode = "preview"

    def on_leave(self):
        self.mode = "preview"

    def _nc(self):
        return max(1, self.a.n_cols)

    def _nr(self):
        return max(1, (self.a.n_leds + self._nc() - 1) // self._nc())

    def _get_idx(self, led):
        b = self.a.matrix_buf[led // 2]
        return (b >> 4) if (led & 1) else (b & 0x0F)

    def _set_idx(self, led, val):
        pos = led // 2
        if pos >= len(self.a.matrix_buf):
            return
        b = self.a.matrix_buf[pos]
        if led & 1:
            self.a.matrix_buf[pos] = (b & 0x0F) | ((val & 0x0F) << 4)
        else:
            self.a.matrix_buf[pos] = (b & 0xF0) | (val & 0x0F)

    def up(self):
        if self.mode == "edit":
            self.cur_row = (self.cur_row - 1) % self._nr()
        elif self.mode == "pen":
            self.pen = (self.pen + 1) % N_PAL_ENTRIES
            self.a._sync_ring()   # mirror the new pen colour on the LED ring

    def down(self):
        if self.mode == "edit":
            self.cur_row = (self.cur_row + 1) % self._nr()
        elif self.mode == "pen":
            self.pen = (self.pen - 1) % N_PAL_ENTRIES
            self.a._sync_ring()

    def left(self):
        if self.mode == "edit":
            if self.cur_col > 0:
                self.cur_col -= 1
            return True
        if self.mode == "pen":
            return True      # consume: stay in the pen picker
        return False          # preview: let the carousel navigate

    def right(self):
        if self.mode == "edit":
            if self.cur_col < self._nc() - 1:
                self.cur_col += 1
            return True
        if self.mode == "pen":
            return True
        return False

    def confirm(self):        # short press
        if self.mode == "preview":
            self.mode = "edit"
            if self.a.output != OUT_DIRECT:
                self.a.output = OUT_DIRECT
                self.a.apply_output()
        elif self.mode == "edit":
            led = self.cur_row * self._nc() + self.cur_col
            self._set_idx(led, self.pen)
            self.a.write_index_buffer()
        # pen: short press does nothing — a long hold sets the colour

    def long_confirm(self):   # long hold
        if self.mode == "edit":
            self.mode = "pen"
        elif self.mode == "pen":
            self.mode = "edit"

    def cancel(self):
        if self.mode == "pen":
            self.mode = "edit"
            return True
        if self.mode == "edit":
            self.mode = "preview"
            return True
        return False          # preview: let the app handle exit

    def long_cancel(self):    # long hold of F while editing erases the cell
        if self.mode == "edit":
            led = self.cur_row * self._nc() + self.cur_col
            self._set_idx(led, 0)
            self.a.write_index_buffer()

    def show_dots(self):
        return self.mode != "pen"   # pen picker shows only the colour ring

    def value(self):
        if self.mode == "preview":
            return "OK to edit"
        if self.mode == "pen":
            return "Pen {}".format(self.pen)
        return "({},{})".format(self.cur_col, self.cur_row)

    def hint(self):
        # preview keeps the shared centred hint; edit draws its own side hints
        # (see draw_extra); pen shows no text at all.
        return "OK = enter editor" if self.mode == "preview" else ""

    def _draw_side_hints(self, ctx):
        """Edit-mode controls placed down the left and right of the grid so the
        matrix keeps the full vertical space (paint/pen on the right, exit/erase
        on the left)."""
        ctx.save()
        ctx.font_size = 12
        ctx.rgb(0.55, 0.58, 0.65)
        ctx.text_align = ctx.LEFT
        ctx.move_to(-116, -8).text("F exit")
        ctx.move_to(-116,  8).text("hold F")
        ctx.move_to(-116, 20).text("erase")
        ctx.text_align = ctx.RIGHT
        ctx.move_to(116, -8).text("OK paint")
        ctx.move_to(116,  8).text("hold OK")
        ctx.move_to(116, 20).text("pen")
        ctx.restore()

    def _draw_palette_edge(self, ctx):
        """The 16 palette colours arranged around the screen edge, with the
        current pen highlighted (a larger swatch ringed in white)."""
        R = 104
        ctx.save()
        for i in range(N_PAL_ENTRIES):
            ang = -math.pi / 2 + i * (2 * math.pi / N_PAL_ENTRIES)
            x = R * math.cos(ang)
            y = R * math.sin(ang)
            rad = 9 if i == self.pen else 6
            if i == 0:
                ctx.rgb(0.12, 0.12, 0.14)   # index 0 = erase / off
            else:
                r, g, b = self.a.palette_colours[i]
                ctx.rgb(f(r), f(g), f(b))
            ctx.begin_path()
            ctx.arc(x, y, rad, 0, 6.2832, False).fill()
            if i == self.pen:
                ctx.line_width = 2
                ctx.rgb(1, 1, 1)
                ctx.begin_path()
                ctx.arc(x, y, rad + 1, 0, 6.2832, False).stroke()
        ctx.restore()

    def draw_extra(self, ctx):
        nc = self._nc()
        nr = self._nr()
        # Compact status near the top (the shared central value line is
        # suppressed via draw_value=False so the grid can use the whole middle).
        # The pen picker shows no text at all — just the colour ring + grid.
        if self.mode != "pen":
            ctx.font_size = 18
            ctx.rgb(*self.value_colour()).move_to(0, -58).text(self.value())
        else:
            self._draw_palette_edge(ctx)

        if self.mode == "edit":
            self._draw_side_hints(ctx)

        vis_c = min(nc, 16)
        vis_r = min(nr, 8)
        cell = max(1, min(int(100 / vis_c), int(100 / vis_r), 26))
        gw = vis_c * cell
        gh = vis_r * cell
        x0 = -gw / 2
        y0 = 8 - gh / 2

        ctx.save()
        # Pen-colour border around the whole grid.
        pr, pg, pb = self.a.palette_colours[self.pen]
        ctx.line_width = 3
        ctx.rgb(f(pr), f(pg), f(pb))
        ctx.rectangle(x0 - 3, y0 - 3, gw + 6, gh + 6).stroke()

        for row in range(vis_r):
            for col in range(vis_c):
                idx = self._get_idx(row * nc + col)
                cx = x0 + col * cell
                cy = y0 + row * cell
                if idx == 0:
                    ctx.rgb(0.12, 0.12, 0.14)   # blank / unpainted cell
                else:
                    r, g, b = self.a.palette_colours[idx]
                    ctx.rgb(f(r), f(g), f(b))
                ctx.rectangle(cx, cy, cell - 1, cell - 1).fill()

        if self.mode == "edit" and self.cur_col < vis_c and self.cur_row < vis_r:
            ctx.line_width = 2
            ctx.rgb(0.0, 0.9, 0.6)
            ctx.rectangle(x0 + self.cur_col * cell - 1,
                          y0 + self.cur_row * cell - 1,
                          cell + 1, cell + 1).stroke()
        ctx.restore()


# ---------------------------------------------------------------------------
# Settings tile  (context-sensitive per-pattern settings)
# ---------------------------------------------------------------------------

class SettingsTile(Tile):
    """Contextual settings for the active pattern. CONFIRM cycles sub-settings."""

    title = "Settings"

    # (label, attr, reg, lo, hi, step)
    _DEFS = {
        2:  [("Tail",     "param1", REG_PARAM1, 1, 8,   1)],
        6:  [("Density",  "param1", REG_PARAM1, 1, 8,   1)],
        7:  [("Hue Step", "param2", REG_PARAM2, 1, 255, 1)],
        8:  [("Wiring",   "param1", REG_PARAM1, 0, 1,   1),
             ("Columns",  "n_cols", REG_N_COLS,  1, 64,  1)],
        9:  [("Flips",    "param1", REG_PARAM1, 1, 8,   1)],
        10: [("Tail",     "param1", REG_PARAM1, 1, 32,  1)],
    }

    def __init__(self, a):
        super().__init__(a)
        self.sub = 0

    def _defs(self):
        return self._DEFS.get(self.a.pattern, [])

    def _current(self):
        d = self._defs()
        return d[self.sub % len(d)] if d else None

    def _ring(self):
        return self.a.output == OUT_RING

    def value(self):
        if self._ring():
            g = MIRROR_GAINS[self.a.mirror_gain]
            return "Gain: x{}".format(g) if g else "Gain: Auto"
        s = self._current()
        if not s:
            return "n/a"
        label, attr, reg, lo, hi, step = s
        v = getattr(self.a, attr)
        # Special display for Rainbow Mtx wiring
        if self.a.pattern == 8 and label == "Wiring":
            return "Wiring: {}".format("Zigzag" if v else "Row")
        return "{}: {}".format(label, v)

    def value_colour(self):
        return (1, 1, 1) if (self._ring() or self._current()) else (0.4, 0.42, 0.48)

    def up(self):
        self._adjust(1)

    def down(self):
        self._adjust(-1)

    def _adjust(self, sign):
        if self._ring():
            a = self.a
            a.mirror_gain = clamp(a.mirror_gain + sign, 0, len(MIRROR_GAINS) - 1)
            _setting_save(SET_GAIN, a.mirror_gain)
            a._mirror_last = None
            return
        s = self._current()
        if not s:
            return
        label, attr, reg, lo, hi, step = s
        v = clamp(getattr(self.a, attr) + sign * step, lo, hi)
        setattr(self.a, attr, v)
        self.a.write_reg(reg, v)
        if attr == "n_cols":
            self.a._leds_changed()
        # Remember this pattern's own setting so switching away and back
        # doesn't pick up a value left behind by a different pattern.
        self.a.pattern_params.setdefault(self.a.pattern, {})[attr] = v

    def confirm(self):
        d = self._defs()
        if d:
            self.sub = (self.sub + 1) % len(d)

    def hint(self):
        if self._ring():
            return "▲▼ ring mirror gain"
        d = self._defs()
        if not d:
            return "no settings for pattern"
        if len(d) > 1:
            return "OK next  ▲▼ value"
        return "▲▼ change"


# ---------------------------------------------------------------------------
# Fallback tile
# ---------------------------------------------------------------------------

class FallbackTile(Tile):
    """Select EEPROM fallback pattern and inactivity timeout; CONFIRM saves."""

    _SUB_PAT  = 0
    _SUB_TO   = 1
    _SUB_SAVE = 2

    def __init__(self, a):
        super().__init__(a)
        self.sub = self._SUB_PAT

    title = "Fallback"

    def value(self):
        if self.sub == self._SUB_PAT:
            return "Pat: {}".format(PATTERNS[self.a.fallback_pat])
        if self.sub == self._SUB_TO:
            t = self.a.idle_timeout
            return "Timeout: {}s".format(t) if t else "Timeout: off"
        st = self.a.save_status()
        return "Save now" if st and st[0] == "not saved" else "All saved"

    def value_colour(self):
        if self.sub != self._SUB_SAVE:
            return (1, 1, 1)
        st = self.a.save_status()
        return (1.0, 0.55, 0.0) if st and st[0] == "not saved" else (0.0, 0.8, 0.55)

    def up(self):
        if self.sub == self._SUB_PAT:
            self.a.fallback_pat = (self.a.fallback_pat - 1) % N_PATTERNS
            self.a.write_reg(REG_FALLBACK, self.a.fallback_pat)
        elif self.sub == self._SUB_TO:
            self.a.idle_timeout = clamp(self.a.idle_timeout + 5, 0, 255)
            self.a.write_reg(REG_IDLE_TO, self.a.idle_timeout)

    def down(self):
        if self.sub == self._SUB_PAT:
            self.a.fallback_pat = (self.a.fallback_pat + 1) % N_PATTERNS
            self.a.write_reg(REG_FALLBACK, self.a.fallback_pat)
        elif self.sub == self._SUB_TO:
            self.a.idle_timeout = clamp(self.a.idle_timeout - 5, 0, 255)
            self.a.write_reg(REG_IDLE_TO, self.a.idle_timeout)

    def confirm(self):
        if self.sub == self._SUB_SAVE:
            self.a.save_to_eeprom()
            self.sub = self._SUB_PAT
        else:
            self.sub = (self.sub + 1) % 3

    def hint(self):
        if self.sub == self._SUB_SAVE:
            return "saves itself after 2 s"
        return "OK next  ▲▼ change"


# ---------------------------------------------------------------------------
# Reset tile
# ---------------------------------------------------------------------------

class ResetTile(Tile):
    title = "Reset"

    def value(self):         return "press OK"
    def value_colour(self):  return (1.0, 0.55, 0.0)
    def confirm(self):       self.a.reset_device()
    def hint(self):          return "OK = factory reset"


# ---------------------------------------------------------------------------
# LED type tile: colour order, RGBW, colour test and "Set colours"
# ---------------------------------------------------------------------------

class LedTypeTile(Tile):
    """OK steps through Order / Type / Test / Set colours.

    Set colours (the X-mass lights' method): the whole strip lights one wire
    byte at a time and asks which colour is seen. Two answers give the
    order; the third byte is what is left. While Test or the questions are
    on screen the strip shows a solid test colour; leaving puts the output
    back."""

    title = "LED Type"
    value_font_size = 26
    _ORDER, _TYPE, _TEST, _SET = range(4)

    def __init__(self, a):
        super().__init__(a)
        self.sub = self._ORDER
        self.test = 0          # TEST_COLOURS index shown in Test
        self.seen = None       # Set colours: answers so far ("", "R", ...)
        self.pick = 0          # Set colours: answer being chosen (0-2 = R/G/B)
        self.done = None       # order just found, shown until the next press
        self.lit = False       # the strip shows a test colour

    def _ok(self):
        return self.a.led_type is not None

    def _order(self):
        return LED_ORDERS[self.a.led_type & 7] if (self.a.led_type & 7) < 6 else "GRB"

    # -- the strip ------------------------------------------------------------
    def _light(self, rgb):
        a = self.a
        r, g, b = rgb
        try:
            a.i2c.writeto_mem(ADDR, REG_GLB_G, bytes([g, r, b]))
        except Exception:
            a.connected = False
            return
        a.write_reg(REG_PATTERN, 1)            # Solid
        a.write_reg(REG_CTRL, CTRL_PAT_EN)
        a._px_active = False                   # Ring: its next frame takes Direct mode again
        a.led_test = True                      # and the mirror waits meanwhile
        self.lit = True

    def _unlight(self):
        if self.lit:
            self.lit = False
            self.a.led_test = False
            self.a.write_primary()
            self.a.apply_output()

    def _light_question(self):
        c = colour_test_colour(self._order(), len(self.seen))
        self._light(TEST_COLOURS[c][1])

    def _set_type(self, t):
        self.a.led_type = t
        self.a.write_reg(REG_LED_TYPE, t)

    def _letters_left(self):
        return [c for c in "RGB" if c not in self.seen]

    # -- Tile ---------------------------------------------------------------------
    def value(self):
        if not self._ok():
            return "needs fw 2.2"
        if self.seen is not None:
            return "Seen: " + TEST_COLOURS["RGB".index(self._letters_left()[self.pick])][0]
        if self.sub == self._ORDER:
            return "Order: " + self._order()
        if self.sub == self._TYPE:
            return "Type: " + ("RGBW" if self.a.led_type & LED_RGBW else "RGB")
        if self.sub == self._TEST:
            return "Test: " + TEST_COLOURS[self.test][0]
        if self.done:
            return "Set: " + self.done
        return "Set colours"

    def value_colour(self):
        if not self._ok():
            return (0.4, 0.42, 0.48)
        if self.seen is not None:
            return TEST_COLOURS["RGB".index(self._letters_left()[self.pick])][1]
        if self.sub == self._SET:
            return (0.0, 0.8, 0.55) if self.done else (1.0, 0.55, 0.0)
        return (1, 1, 1)

    def _step(self, d):
        if not self._ok():
            return
        a = self.a
        self.done = None
        if self.seen is not None:
            self.pick = (self.pick + d) % len(self._letters_left())
        elif self.sub == self._ORDER:
            o = (a.led_type & 7) if (a.led_type & 7) < 6 else 0
            self._set_type((a.led_type & LED_RGBW) | ((o + d) % len(LED_ORDERS)))
        elif self.sub == self._TYPE:
            self._set_type(a.led_type ^ LED_RGBW)
        elif self.sub == self._TEST:
            self.test = (self.test + d) % len(TEST_COLOURS)
            self._light(TEST_COLOURS[self.test][1])
        else:                                   # Set colours: start the questions
            self.seen = ""
            self.pick = 0
            self._light_question()

    def up(self):   self._step(-1)
    def down(self): self._step(1)

    def confirm(self):
        if not self._ok():
            return
        if self.seen is not None:
            self.seen += self._letters_left()[self.pick]
            self.pick = 0
            if len(self.seen) < 2:
                self._light_question()
                return
            order = order_from_answers(self.seen)
            self.seen = None
            self._set_type((self.a.led_type & LED_RGBW) | LED_ORDERS.index(order))
            self.done = order
            self._light(TEST_COLOURS[0][1])     # should now be red
            return
        self.done = None
        self.sub = (self.sub + 1) % 4
        if self.sub == self._TEST:
            self._light(TEST_COLOURS[self.test][1])
        else:
            self._unlight()

    def cancel(self):
        if self.seen is not None:
            self.seen = None
            self._unlight()
            return True
        return False

    def on_leave(self):
        self.seen = None
        self.done = None
        self.sub = self._ORDER
        self._unlight()

    def hint(self):
        if not self._ok():
            return "colour order needs fw 2.2"
        if self.seen is not None:
            return "Q%d of 2: colour lit? ▲▼ OK" % (len(self.seen) + 1)
        if self.sub == self._SET:
            return "should be red  OK next" if self.done else "▲▼ start  OK next"
        if self.sub == self._TEST:
            return "▲▼ colour  OK next"
        return "OK next  ▲▼ change"


# ---------------------------------------------------------------------------
# Firmware tile
# ---------------------------------------------------------------------------

class FirmwareTile(Tile):
    title = "Firmware"
    value_font_size = 26

    def value(self):
        if self.a.fw_status() == "old":
            return "2.0 or older"
        return "%d.%d" % self.a.fw_version

    def value_colour(self):
        st = self.a.fw_status()
        if st == "ok":
            return (0.0, 0.8, 0.55)
        if st == "old":
            return (1.0, 0.55, 0.0)
        return (0.93, 0.14, 0.0)

    def hint(self):
        st = self.a.fw_status()
        if st == "ok":
            return "version check OK"
        if st == "old":
            return "no version marker"
        return "needs firmware 2.x or 3.x"


# ---------------------------------------------------------------------------
# Badge settings (Ring output and mirror gain survive a restart)
# ---------------------------------------------------------------------------

def _setting(key, default):
    try:
        v = settings.get(key, default)
        return default if v is None else v
    except Exception:
        return default


def _setting_save(key, value):
    try:
        settings.set(key, value)
        settings.save()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

def _running_resident(me):
    """Another running Space Unicorn app started from the hexpansion's EEPROM,
    or None."""
    try:
        from system.scheduler import scheduler
        for other in scheduler.apps:
            if (other is not me
                    and other.__class__.__name__ == "SpaceUnicornApp"
                    and getattr(other, "_is_resident", False)):
                return other
    except Exception:
        pass
    return None


def _app_running(a):
    try:
        from system.scheduler import scheduler
        return a in scheduler.apps
    except Exception:
        return True   # can't tell: assume it is


OWNER_CHECK_MS = 1000   # how often a lease held by a stopped app is looked for


class SpaceUnicornApp(app.App):

    # Provides the neopixels and merged_neopixels capabilities (compact form,
    # read by the badge for hexpansion apps and for apps with no tildagon.json).
    CAP = ["@neopixels/", "@merged_neopixels/"]

    # -- The capability's attributes. They live on the "host": this app, or the
    #    copy started from the hexpansion's EEPROM when that one is running, so
    #    both copies share one lease and one strip (see __init__).

    @property
    def led_owner(self):
        return self._host._led_owner

    @led_owner.setter
    def led_owner(self, owner):
        self._host._led_owner = owner

    @property
    def inner_leds(self):
        return self._host._inner_leds

    @property
    def leds(self):
        return self._host._leds

    @property
    def LED_GROUPS(self):  # pylint: disable=invalid-name
        return self._host._led_groups

    def setup_led_group(self, led_group_name):
        """merged_neopixels: make `leds` the named logical layout."""
        h = self._host
        if led_group_name not in h._led_groups:
            raise KeyError("No such LED group: {}".format(led_group_name))
        h._group_name = led_group_name
        if led_group_name == "line":
            h._leds = h._inner_leds          # one to one: skip the wrapper
        else:
            h._leds = neopixel.MergedNeoPixel(h._inner_leds,
                                              h._led_groups[led_group_name])

    def __init__(self, config=None):
        super().__init__()
        self.config = config
        self.button_states = Buttons(self)

        # Register mirrors (R/G/B order internally; G/R/B on the wire)
        self.ctrl         = 0
        self.pattern      = 1
        self.speed        = 10
        self.fallback_pat = 7     # Rainbow as default fallback
        self.n_leds       = 64
        self.n_cols       = 8
        self.idle_timeout = 0
        self.param1       = 1
        self.param2       = 5     # default rainbow hue step
        self.pal_sel      = 0

        # Remembers each pattern's own param1/param2/n_cols so switching
        # patterns doesn't leak one pattern's setting into another's register.
        self.pattern_params = {}

        self.prim = list(USER_PRIM)
        self.sec  = list(USER_SEC)
        self.palette_colours = [list(c) for c in _DEFAULT_PALETTE]

        # 4-bit packed index buffer: 176 bytes covers 352 LEDs
        self.matrix_buf = bytearray(176)

        self.output = OUT_PATTERN

        # (major, minor) read from the firmware; (0, 0) = no version marker
        self.fw_version = (0, 0)
        self.fb_size = 0          # frame buffer bytes (firmware 3.0+), 0 = none
        self._fw_warned = False   # unsupported-firmware notice dismissed

        self.i2c          = None
        self.port         = None
        self.connected    = False
        self._scan_timer  = 0
        self._saved_sig   = None   # settings the EEPROM holds (None: not known yet)
        self._last_sig    = None   # settings at the last check
        self._dirty_ms    = 0      # how long they have stayed as they are, unsaved
        self._since_save  = SAVED_SHOW_MS   # ms since the last save, for "saved"
        self._ring_owned  = False

        # CONFIRM / CANCEL long-press tracking (see update())
        self._confirm_ms   = 0
        self._confirm_long = False
        self._cancel_ms    = 0
        self._cancel_long  = False

        cfg_port = getattr(config, "port", None) if config else None
        self._is_resident  = cfg_port is not None
        self._want_fg      = self._is_resident
        self._can_relaunch = HAS_LAUNCHER_ADD and self._is_resident

        # NeoPixel capability. The copy in /apps, opened while the EEPROM copy
        # is running, hands the capability to that one: it lists none itself
        # and its led_owner / leds are the EEPROM copy's.
        self._host = self
        if not self._is_resident:
            other = _running_resident(self)
            if other is not None:
                self._host = other
                self.CAP = []
        self._led_owner   = None
        self._inner_leds  = UnicornPixels(self, self.n_leds)
        self._led_groups  = {}
        self._group_name  = "line"
        self._leds        = self._inner_leds
        self._px_active   = False   # the hexpansion is showing pixels
        # Ring mirror
        self.mirror_gain  = clamp(_setting(SET_GAIN, MIRROR_GAIN_DEFAULT), 0, len(MIRROR_GAINS) - 1)
        self._mirror_ring = bytearray(36)
        self._mirror_last = None      # last ring frame sent (None = send next)
        self._mirror_wait = 0
        self.led_test     = False     # LED Type tile is showing a test colour
        self._px_had_owner = False  # an app held the lease while it was
        self._owner_check = 0
        self._rebuild_leds()

        self.tiles = [
            OutputTile(self),            # TILE_OUTPUT   = 0
            PatternTile(self),           # TILE_PATTERN  = 1
            SettingsTile(self),          # TILE_SETTINGS = 2
            SpeedTile(self),             # TILE_SPEED    = 3
            LEDsTile(self),              # TILE_LEDS     = 4
            MatrixTile(self),            # TILE_MATRIX   = 5
            PaletteEditorTile(self),     # TILE_PAL_ED   = 6
            ColourTile(self),            # TILE_COLOUR   = 7
            PredefinedPaletteTile(self), # TILE_PAL_PRE  = 8
            MatrixEditorTile(self),      # TILE_MTX_ED   = 9
            FallbackTile(self),          # TILE_FALLBACK = 10
            ResetTile(self),             # TILE_RESET    = 11
            LedTypeTile(self),           # TILE_LED_TYPE = 12
            FirmwareTile(self),          # TILE_FIRMWARE = 13
        ]
        self.idx = 0

        self.find_device()

        eventbus.on_async(RequestForegroundPushEvent, self._resume,    self)
        eventbus.on_async(RequestForegroundPopEvent,  self._pause,     self)
        eventbus.on_async(HexpansionMountedEvent,     self._mounted,   self)
        eventbus.on_async(HexpansionUnmountedEvent,   self._unmounted, self)

        if self._can_relaunch:
            eventbus.emit(HexpansionAppLauncherAddEvent(cfg_port, "Space Unicorn"))

    # -----------------------------------------------------------------------
    # I2C layer
    # -----------------------------------------------------------------------

    def find_device(self):
        """Locate the unicorn: prefer the launch port, else scan ports 1-6."""
        candidates = []
        cfg_port = getattr(self.config, "port", None) if self.config else None
        if cfg_port:
            candidates.append(cfg_port)
        candidates += [p for p in range(1, 7) if p != cfg_port]
        for port in candidates:
            try:
                i2c = I2C(port)
                if ADDR in i2c.scan():
                    self.i2c = i2c
                    self.port = port
                    self.connected = True
                    self.read_state()
                    return True
            except Exception:
                continue
        self.i2c = None
        self.connected = False
        return False

    def write_reg(self, reg, val):
        try:
            self.i2c.writeto_mem(ADDR, reg, bytes([val & 0xFF]))
            return True
        except Exception:
            self.connected = False
            return False

    def read_reg(self, reg, default=0):
        try:
            return self.i2c.readfrom_mem(ADDR, reg, 1)[0]
        except Exception:
            self.connected = False
            return default

    def write_n_leds(self):
        self.write_reg(REG_N_LEDS_LO,  self.n_leds & 0xFF)
        self.write_reg(REG_N_LEDS_HI, (self.n_leds >> 8) & 0xFF)

    def write_primary(self):
        # Wire order is G, R, B; self.prim is R, G, B
        self.write_reg(REG_GLB_G, self.prim[1])
        self.write_reg(REG_GLB_R, self.prim[0])
        self.write_reg(REG_GLB_B, self.prim[2])

    def write_secondary(self):
        self.write_reg(REG_SEC_G, self.sec[1])
        self.write_reg(REG_SEC_R, self.sec[0])
        self.write_reg(REG_SEC_B, self.sec[2])

    def write_palette_slot(self, slot):
        """Write one palette entry to the device (G, R, B wire order)."""
        r, g, b = self.palette_colours[slot]
        try:
            self.i2c.writeto_mem(ADDR, PAL_BASE + slot * 3, bytes([g, r, b]))
        except Exception:
            self.connected = False

    def write_full_palette(self):
        """Write all 16 palette entries in one I2C transaction."""
        buf = bytearray(48)
        for i, (r, g, b) in enumerate(self.palette_colours):
            buf[i * 3]     = g
            buf[i * 3 + 1] = r
            buf[i * 3 + 2] = b
        try:
            self.i2c.writeto_mem(ADDR, PAL_BASE, buf)
        except Exception:
            self.connected = False

    def write_index_buffer(self):
        try:
            self.i2c.writeto_mem(ADDR, IDX_BASE, self.matrix_buf)
        except Exception:
            self.connected = False

    def read_fw_version(self):
        """Read the firmware version marker (registers 0x0E/0x0F)."""
        try:
            d = self.i2c.readfrom_mem(ADDR, REG_FW_MAJOR, 2)
            self.fw_version = (d[0], d[1])
        except Exception:
            self.connected = False
            self.fw_version = (0, 0)
        # Frame buffer size, 0 if this firmware has none
        self.fb_size = 0
        if self.fw_version >= (3, 0):
            try:
                if self.i2c.readfrom_mem(ADDR, REG_CAPS, 1)[0] & CAPS_FB:
                    d = self.i2c.readfrom_mem(ADDR, REG_FB_SIZE_LO, 2)
                    self.fb_size = d[0] | (d[1] << 8)
            except Exception:
                self.connected = False

    def fw_status(self):
        """'ok' = firmware 2.x with a marker, 'old' = no marker (2.0 or
        older), 'bad' = a version this app doesn't know."""
        if self.fw_version == (0, 0):
            return "old"
        if self.fw_version[0] in FW_MAJORS_OK:
            return "ok"
        return "bad"

    def read_state(self):
        """Seed the UI from the live device registers."""
        self.read_fw_version()
        self.ctrl         = self.read_reg(REG_CTRL)
        self.pattern      = self.read_reg(REG_PATTERN, 1)
        self.speed        = self.read_reg(REG_SPEED, 10)
        self.fallback_pat = self.read_reg(REG_FALLBACK, 7)
        lo = self.read_reg(REG_N_LEDS_LO, 64)
        hi = self.read_reg(REG_N_LEDS_HI, 0)
        self.n_leds       = lo | (hi << 8)
        self.n_cols       = self.read_reg(REG_N_COLS, 8)
        self.idle_timeout = self.read_reg(REG_IDLE_TO, 0)
        self.param1       = self.read_reg(REG_PARAM1, 1)
        self.param2       = self.read_reg(REG_PARAM2, 5)
        self.pal_sel      = self.read_reg(REG_PAL_SEL, 0)
        # None = firmware without LED types (before 2.2): the tile says so
        self.led_type = self.read_reg(REG_LED_TYPE, 0) if self.fw_version >= LED_TYPE_FW else None
        self._seed_pattern_params(self.pattern)

        # Colours — read in R/G/B order from the separate register addresses
        self.prim = [
            self.read_reg(REG_GLB_R),
            self.read_reg(REG_GLB_G),
            self.read_reg(REG_GLB_B),
        ]
        self.sec = [
            self.read_reg(REG_SEC_R),
            self.read_reg(REG_SEC_G),
            self.read_reg(REG_SEC_B),
        ]

        # Read 16-colour palette in one block
        try:
            raw = self.i2c.readfrom_mem(ADDR, PAL_BASE, 48)
            for i in range(N_PAL_ENTRIES):
                g = raw[i * 3]
                r = raw[i * 3 + 1]
                b = raw[i * 3 + 2]
                self.palette_colours[i] = [r, g, b]
        except Exception:
            self.connected = False

        # Slots 0 and 1 are aliases for primary and secondary
        self.palette_colours[0] = list(self.prim)
        self.palette_colours[1] = list(self.sec)
        self._saved_sig = self._last_sig = self._settings_sig()   # what it powers up with
        self._dirty_ms = 0

        if self.ctrl & CTRL_IDX_EN:
            self.output = OUT_DIRECT
        elif self.ctrl & CTRL_PAT_EN:
            if self.pattern == 0:
                self.output = OUT_OFF
            elif self.pattern == 1:
                self.output = OUT_SOLID
            else:
                self.output = OUT_PATTERN
        else:
            self.output = OUT_PATTERN
        if _setting(SET_RING, False):
            self.output = OUT_RING     # badge-side mode: the ATtiny can't know it

        self._leds_changed()

    def apply_output(self):
        ring = self.output == OUT_RING
        if ring != bool(_setting(SET_RING, False)):
            _setting_save(SET_RING, ring)
        if not ring and self._px_active and self._led_owner in (None, self):
            # Leaving Ring: the mirror changed the palette and the idle timeout
            self._px_active = False
            self._px_had_owner = False
            self.write_full_palette()
            self.write_reg(REG_IDLE_TO, self.idle_timeout)
        if ring:
            self._mirror_last = None   # send the next ring frame straight away
            self._mirror_wait = 0
        elif self.output == OUT_PATTERN:
            self.write_reg(REG_PATTERN, self.pattern)
            self.write_reg(REG_CTRL, CTRL_PAT_EN)
            self.ctrl = CTRL_PAT_EN
        elif self.output == OUT_SOLID:
            self.write_primary()
            self.write_reg(REG_PATTERN, 1)   # PAT_SOLID
            self.write_reg(REG_CTRL, CTRL_PAT_EN)
            self.ctrl = CTRL_PAT_EN
        elif self.output == OUT_OFF:
            self.write_reg(REG_PATTERN, 0)
            self.write_reg(REG_CTRL, CTRL_PAT_EN)
            self.ctrl = CTRL_PAT_EN
        elif self.output == OUT_DIRECT:
            self.write_reg(REG_CTRL, CTRL_IDX_EN)
            self.ctrl = CTRL_IDX_EN
            self.write_index_buffer()

    def _seed_pattern_params(self, pid):
        """Cache pid's current param1/param2/n_cols without writing registers
        — used right after reading live state so an EEPROM-restored value
        becomes that pattern's remembered setting instead of being discarded."""
        defaults = PATTERN_PARAM_DEFAULTS.get(pid)
        if not defaults:
            return
        cache = self.pattern_params.setdefault(pid, {})
        for attr in defaults:
            cache[attr] = getattr(self, attr)

    def _apply_pattern_params(self, pid):
        """Recall pid's own param1/param2/n_cols (seeding from defaults the
        first time) and push them to the device."""
        defaults = PATTERN_PARAM_DEFAULTS.get(pid)
        if not defaults:
            return
        cache = self.pattern_params.setdefault(pid, dict(defaults))
        regs = {"param1": REG_PARAM1, "param2": REG_PARAM2, "n_cols": REG_N_COLS}
        for attr, val in cache.items():
            setattr(self, attr, val)
            self.write_reg(regs[attr], val)
        if "n_cols" in cache:
            self._leds_changed()

    def set_pattern(self, pid):
        self.pattern = pid
        self.output  = OUT_PATTERN
        self.write_reg(REG_PATTERN, pid)
        self.write_reg(REG_CTRL, CTRL_PAT_EN)
        self.ctrl = CTRL_PAT_EN
        self._apply_pattern_params(pid)

    def set_predefined_palette(self, pid):
        self.pal_sel = pid
        self.write_reg(REG_PAL_SEL, pid)
        if pid == 0:
            self.prim = list(USER_PRIM)
            self.sec  = list(USER_SEC)
            self.write_primary()
            self.write_secondary()
        else:
            time.sleep_ms(10)   # allow firmware to load palette on STOP
            self.prim = [self.read_reg(REG_GLB_R), self.read_reg(REG_GLB_G), self.read_reg(REG_GLB_B)]
            self.sec  = [self.read_reg(REG_SEC_R), self.read_reg(REG_SEC_G), self.read_reg(REG_SEC_B)]
        self.palette_colours[0] = list(self.prim)
        self.palette_colours[1] = list(self.sec)
        if self._ring_owned:
            self.ring_preview_colour(self.prim)

    def reset_device(self):
        self.write_reg(REG_CTRL, CTRL_RST)
        time.sleep_ms(50)
        self.read_state()

    def save_to_eeprom(self):
        """Assert CTRL_SAVE to trigger a firmware EEPROM write of current state."""
        if self._px_active:
            # Pixels (Ring, or another app) sit over the palette and turn the
            # idle timeout off: save the real ones, then put pixel mode back
            # and let the mirror send its frame again
            self.write_full_palette()
            self.write_reg(REG_IDLE_TO, self.idle_timeout)
            self._mirror_last = None
        self.write_reg(REG_CTRL, self.ctrl | CTRL_SAVE)
        time.sleep_ms(20)
        if self._px_active:
            self.write_reg(REG_IDLE_TO, 0)
        self._saved_sig = self._last_sig = self._settings_sig()
        self._dirty_ms = 0
        self._since_save = 0

    def save_status(self):
        """("not saved" | "saved", colour) for the top of the screen, or None."""
        if self._saved_sig is None:
            return None
        if self._settings_sig() != self._saved_sig:
            return ("not saved", (1.0, 0.55, 0.0))
        if self._since_save < SAVED_SHOW_MS:
            return ("saved", (0.0, 0.8, 0.55))
        return None

    def _settings_sig(self):
        """Everything CTRL_SAVE keeps, as this app last set it."""
        return (self.pattern, self.speed, self.fallback_pat, self.n_leds, self.n_cols,
                self.idle_timeout, self.param1, self.param2, self.pal_sel,
                tuple(self.prim), tuple(self.sec),
                tuple([tuple(c) for c in self.palette_colours]))

    def _autosave(self, delta, now=False):
        """Save the settings once they have stayed changed for AUTOSAVE_MS, or
        straight away with now (leaving the app). Never while another app holds
        the strip: its frames are not settings."""
        if not self.connected or self._host is not self or self._leds_locked():
            return
        sig = self._settings_sig()
        if self._saved_sig is None:
            self._saved_sig = sig
        if sig == self._saved_sig:
            self._dirty_ms = 0
            if self._since_save < SAVED_SHOW_MS:
                self._since_save += delta
            return
        if sig != self._last_sig:   # changed again: wait for it to settle
            self._last_sig = sig
            self._dirty_ms = 0
        self._dirty_ms += delta
        if now or self._dirty_ms >= AUTOSAVE_MS:
            self.save_to_eeprom()

    # -----------------------------------------------------------------------
    # NeoPixel capability (provider side)
    # -----------------------------------------------------------------------

    def _rebuild_leds(self):
        """Size the pixel string to the LED count and rebuild LED_GROUPS from
        it and the matrix width. Called when either changes."""
        if self._host is not self:
            return
        px = self._inner_leds
        px.resize(self.n_leds)
        n = px.n
        nc = clamp(self.n_cols, 1, n)
        nr = (n + nc - 1) // nc

        def cell(row, col):
            return row * nc + col

        def zigzag(row, col):   # serpentine wiring: odd rows run backwards
            return row * nc + (col if row % 2 == 0 else nc - 1 - col)

        groups = {
            "line":    tuple((i,) for i in range(n)),
            "mirror":  tuple((i, n - 1 - i) if i != n - 1 - i else (i,)
                             for i in range((n + 1) // 2)),
            "ring12":  tuple(tuple(range(k * n // 12, (k + 1) * n // 12))
                             or ((k * n // 12) % n,)
                             for k in range(12)),
            "rows":    tuple(tuple(c for c in range(cell(r, 0), cell(r, nc)) if c < n)
                             for r in range(nr)),
            "columns": tuple(tuple(cell(r, c) for r in range(nr) if cell(r, c) < n)
                             for c in range(nc)),
            "zigzag":  tuple((zigzag(r, c),) for r in range(nr) for c in range(nc)
                             if zigzag(r, c) < n),
        }
        self._led_groups = groups
        self.setup_led_group(self._group_name if self._group_name in groups else "line")

    def _leds_changed(self):
        """The LED count or matrix width changed here: resize the host's
        pixel string to match."""
        h = self._host
        h.n_leds = self.n_leds
        h.n_cols = self.n_cols
        h._rebuild_leds()

    def _leds_locked(self):
        """True while another app holds the strip through the capability."""
        owner = self.led_owner
        return owner is not None and owner is not self and owner is not self._host

    def _px_take(self, ctrl):
        """Put the hexpansion into pixel mode before the first frame.
        ctrl: CTRL_IDX_EN for the 16-colour path; None for the frame buffer,
        which sets CTRL itself with every frame."""
        h = self._host
        if h._px_active:
            return True
        # No idle timeout while another app draws (a still frame would revert
        # to the fallback pattern), and Direct mode shows the index buffer.
        if not h.write_reg(REG_IDLE_TO, 0):
            return False
        if ctrl is not None and not h.write_reg(REG_CTRL, ctrl):
            return False
        h._px_active = True
        h._px_had_owner = h._led_owner is not None
        return True

    def _px_restore(self):
        """Put back what the hexpansion showed before another app drew on it:
        the palette, the Direct-mode buffer, the idle timeout and the output."""
        h = self._host
        if not h._px_active:
            return
        h._px_active = False
        h._px_had_owner = False
        if not h.connected:
            return
        h.write_full_palette()
        h.write_reg(REG_IDLE_TO, h.idle_timeout)
        h.apply_output()

    def _check_leds(self, delta, ui):
        """Run each frame on the host. Restores the hexpansion when the app
        holding the lease lets go (or stops without letting go). With `ui`
        (this app's own screen is open) a frame drawn with no lease at all is
        also given back, so the menu always works on what it shows."""
        if self._host is not self:
            return
        owner = self._led_owner
        if owner is not None and owner is not self:
            if self._px_active:
                self._px_had_owner = True
            self._owner_check += delta
            if self._owner_check >= OWNER_CHECK_MS:
                self._owner_check = 0
                if not _app_running(owner):
                    self._led_owner = None   # lease of a stopped app
            return
        self._owner_check = 0
        if self._px_active and (self._px_had_owner or (ui and self.output != OUT_RING)):
            self._px_restore()

    # -----------------------------------------------------------------------
    # Badge LED ring (colour preview on ColourTile slot 0)
    # -----------------------------------------------------------------------

    def ring_take(self, colour=None):
        col = colour if colour is not None else self.prim
        if not self._ring_owned:
            self._ring_owned = True
            eventbus.emit(PatternDisable())
        # Always refresh the colour, even if we already own the ring, so
        # entering a colour tile updates it to that tile's current colour.
        self.ring_preview_colour(col)

    def ring_preview_colour(self, rgb):
        if not self._ring_owned:
            return
        col = (rgb[0], rgb[1], rgb[2])
        try:
            for i in range(12):
                tildagonos.leds[i + 1] = col
            tildagonos.leds.write()
        except Exception:
            pass

    def ring_release(self):
        if not self._ring_owned:
            return
        self._ring_owned = False
        try:
            for i in range(12):
                tildagonos.leds[i + 1] = (0, 0, 0)
            tildagonos.leds.write()
        except Exception:
            pass
        eventbus.emit(PatternEnable())

    def _ring_colour_for(self, tile):
        """The colour a tile wants mirrored on the ring, or None if it doesn't
        own the ring."""
        if isinstance(tile, ColourTile):
            return tile._col()
        if isinstance(tile, PaletteEditorTile):
            return self.palette_colours[tile.slot]
        if isinstance(tile, MatrixEditorTile):
            # Mirror the pen colour on the ring in every mode (incl. preview),
            # so it shows the moment the tile loads. Erase pen (0) shows dark.
            return [0, 0, 0] if tile.pen == 0 else self.palette_colours[tile.pen]
        return None

    def _sync_ring(self):
        """Take/refresh or release the ring to match the current tile. Driven
        centrally (after navigation) so moving between two ring-owning tiles
        just refreshes the colour without PatternDisable/Enable churn."""
        if not self.connected:
            return
        col = self._ring_colour_for(self.tiles[self.idx])
        if col is not None:
            self.ring_take(col)   # takes if needed; always refreshes the colour
        else:
            self.ring_release()

    # -----------------------------------------------------------------------
    # Input helper
    # -----------------------------------------------------------------------

    def _pressed(self, sys_key, joy_key=None):
        """True if the system button OR its joystick equivalent is pressed."""
        if self.button_states.get(BUTTON_TYPES[sys_key]):
            return True
        if joy_key and HAS_JOYSTICK:
            return self.button_states.get(_JOY[joy_key])
        return False

    # -----------------------------------------------------------------------
    # Lifecycle
    # -----------------------------------------------------------------------

    async def _resume(self, _: RequestForegroundPushEvent):
        if not self.connected:
            self.find_device()
        self._sync_ring()

    async def _pause(self, _: RequestForegroundPopEvent):
        self._autosave(0, True)
        self.ring_release()

    def _mirror_gain256(self):
        """The mirror's gain as a whole number, x256."""
        g = MIRROR_GAINS[self.mirror_gain]
        if g:
            return g * 256
        pb = _setting("pattern_brightness", 0.1)
        try:
            pb = float(pb)
        except (TypeError, ValueError):
            pb = 0.1
        return int(256 / pb) if pb > 0.01 else 256 * 100

    def _mirror(self, delta):
        """Ring output: copy badge LEDs 1-12 onto the strip. Runs in
        background_update, so it carries on with the app closed or minimised;
        pauses while another app holds the strip."""
        if (self.output != OUT_RING or self.led_test or self._host is not self or not self.connected
                or self._led_owner not in (None, self)):
            return
        self._mirror_wait -= delta
        if self._mirror_wait > 0:
            return
        g256 = self._mirror_gain256()
        ring = self._mirror_ring
        leds = tildagonos.leds
        try:
            for k in range(12):
                c = leds[k + 1]
                j = 3 * k
                for m in range(3):
                    v = (c[m] * g256) >> 8
                    ring[j + m] = 255 if v > 255 else v
        except Exception:
            self._mirror_wait = 1000
            return
        if self._px_active and self._mirror_last == ring:
            self._mirror_wait = MIRROR_MS      # nothing new on the ring
            return
        px = self._inner_leds
        buf = px.buf
        n = px.n
        for i in range(n):
            k = 3 * ((i * 12) // n)    # ring LED this strip LED shows
            j = 3 * i
            buf[j] = ring[k]
            buf[j + 1] = ring[k + 1]
            buf[j + 2] = ring[k + 2]
        t0 = time.ticks_ms()
        px.write()
        cost = time.ticks_diff(time.ticks_ms(), t0)
        self._mirror_last = bytes(ring)
        # Leave the badge at least two thirds of its time on long strips
        self._mirror_wait = MIRROR_MS if cost * 3 < MIRROR_MS else cost * 3

    def background_update(self, delta):
        self._check_leds(delta, False)
        self._mirror(delta)
        self._autosave(delta)
        if self._want_fg:
            self._want_fg = False
            eventbus.emit(RequestForegroundPushEvent(self))

    async def _mounted(self, _):
        if not self.connected:
            self.find_device()
        if self._is_resident:
            self._want_fg = True

    async def _unmounted(self, e):
        if self.connected and getattr(e, "port", None) == self.port:
            self.connected = False
            self.i2c = None
            self.ring_release()
            # Unplugged, the ATtiny restarts in its saved state: nothing to
            # restore when it comes back.
            self._px_active = False
            self._px_had_owner = False

    def _goto(self, new_idx):
        new_idx %= len(self.tiles)
        if new_idx == self.idx:
            return
        self.tiles[self.idx].on_leave()
        self.idx = new_idx
        self.tiles[self.idx].on_enter()
        self._sync_ring()

    # -----------------------------------------------------------------------
    # Update
    # -----------------------------------------------------------------------

    def update(self, delta):
        btn  = self.button_states
        tile = self.tiles[self.idx]

        # CANCEL: short press = cancel() (leave a mode / exit the app); long
        # hold = long_cancel() (e.g. erase the selected pixel). Tracked like
        # CONFIRM below — act on release, ignore other buttons while held.
        if self._pressed("CANCEL", "B"):
            self._cancel_ms += delta
            if not self._cancel_long and self._cancel_ms >= LONG_PRESS_MS:
                self._cancel_long = True
                tile.long_cancel()
                self._sync_ring()
            return
        elif self._cancel_ms > 0:
            was_long = self._cancel_long
            self._cancel_ms = 0
            self._cancel_long = False
            if not was_long:
                if tile.cancel():
                    self._sync_ring()
                else:
                    self._autosave(0, True)
                    self.ring_release()
                    if self._can_relaunch:
                        self.minimise()
                    else:
                        eventbus.emit(RequestStopAppEvent(self))
            return

        if not self.connected:
            self._scan_timer += delta
            if self._scan_timer > 1000:
                self._scan_timer = 0
                self.find_device()
            return

        # While another app draws on the strip (neopixels capability) the
        # tiles are read-only: F still leaves, nothing else does anything.
        self._check_leds(delta, True)
        if self._leds_locked():
            btn.clear()
            return

        # Unsupported firmware: show a notice until OK is pressed once
        if not self._fw_warned and self.fw_status() == "bad":
            if self._pressed("CONFIRM", "A"):
                btn.clear()
                self._fw_warned = True
            return

        # CONFIRM: distinguish a short press (confirm) from a long hold
        # (long_confirm). Track the hold duration rather than consuming the
        # press immediately, and act on release. While OK is held, ignore the
        # other buttons.
        if self._pressed("CONFIRM", "A"):
            self._confirm_ms += delta
            if not self._confirm_long and self._confirm_ms >= LONG_PRESS_MS:
                self._confirm_long = True
                tile.long_confirm()
                self._sync_ring()
            return
        elif self._confirm_ms > 0:
            was_long = self._confirm_long
            self._confirm_ms = 0
            self._confirm_long = False
            if not was_long:
                tile.confirm()
                self._sync_ring()
            return

        if self._pressed("LEFT", "LEFT"):
            btn.clear()
            if not tile.left():
                self._goto(self.idx - 1)
        elif self._pressed("RIGHT", "RIGHT"):
            btn.clear()
            if not tile.right():
                self._goto(self.idx + 1)
        elif self._pressed("UP", "UP"):
            btn.clear()
            tile.up()
        elif self._pressed("DOWN", "DOWN"):
            btn.clear()
            tile.down()

        # Safety: release the ring if the *current* tile doesn't want it. Use
        # _ring_colour_for (the single source of truth) rather than a hardcoded
        # type list — otherwise the Matrix Editor's ring gets dropped here every
        # frame. Re-fetch the current tile: `tile` above is pre-navigation.
        cur = self.tiles[self.idx]
        if self._ring_owned and self._ring_colour_for(cur) is None:
            self.ring_release()

    # -----------------------------------------------------------------------
    # Draw
    # -----------------------------------------------------------------------

    def draw(self, ctx):
        ctx.rgb(0.05, 0.06, 0.10).rectangle(-120, -120, 240, 240).fill()

        if not self.connected:
            self._draw_status(ctx, "Space Unicorn", "not found", (0.93, 0.14, 0.0))
            return

        if self._leds_locked():
            owner = self.led_owner
            self._draw_status(ctx, "LEDs in use",
                              "by " + owner.__class__.__name__, (1.0, 0.55, 0.0))
            return

        if not self._fw_warned and self.fw_status() == "bad":
            self._draw_status(ctx, "Firmware %d.%d" % self.fw_version,
                              "not supported: OK to go on", (1.0, 0.55, 0.0))
            return

        tile = self.tiles[self.idx]

        ctx.save()
        ctx.text_align    = ctx.CENTER
        ctx.text_baseline = ctx.MIDDLE

        ctx.font_size = 20
        ctx.rgb(0.6, 0.7, 0.9).move_to(0, -84).text(tile.title.upper())

        status = self.save_status()
        if status:
            ctx.font_size = 14
            ctx.rgb(*status[1]).move_to(0, -104).text(status[0])

        if tile.draw_value:
            ctx.font_size = tile.value_font_size
            ctx.rgb(*tile.value_colour()).move_to(0, -8).text(tile.value())

        tile.draw_extra(ctx)

        ctx.font_size = 16
        ctx.rgb(0.55, 0.58, 0.65).move_to(0, 74).text(tile.hint())

        ctx.restore()
        if tile.show_dots():
            self._draw_dots(ctx)

    def _draw_status(self, ctx, title, subtitle, colour):
        ctx.save()
        ctx.text_align    = ctx.CENTER
        ctx.text_baseline = ctx.MIDDLE
        ctx.font_size = 26
        ctx.rgb(*colour).move_to(0, -12).text(title)
        ctx.font_size = 16
        ctx.rgb(0.85, 0.85, 0.85).move_to(0, 18).text(subtitle)
        ctx.restore()

    def draw_swatch(self, ctx, x, y, rgb, label, w=30, h=22):
        ctx.save()
        ctx.rgb(f(rgb[0]), f(rgb[1]), f(rgb[2]))
        ctx.rectangle(x, y, w, h).fill()
        ctx.line_width = 1
        ctx.rgb(0.7, 0.7, 0.75)
        ctx.rectangle(x, y, w, h).stroke()
        if label:
            ctx.text_align    = ctx.CENTER
            ctx.text_baseline = ctx.MIDDLE
            ctx.font_size = 12
            ctx.rgb(0.8, 0.82, 0.88).move_to(x + w / 2, y + h + 9).text(label)
        ctx.restore()

    def _draw_dots(self, ctx):
        ctx.save()
        n   = len(self.tiles)
        gap = 10
        x0  = -(n - 1) * gap / 2
        y   = 100
        for i in range(n):
            ctx.begin_path()
            if i == self.idx:
                ctx.rgb(0.0, 0.8, 0.55)
                ctx.arc(x0 + i * gap, y, 3.5, 0, 6.2832, False)
            else:
                ctx.rgb(0.35, 0.38, 0.45)
                ctx.arc(x0 + i * gap, y, 2.5, 0, 6.2832, False)
            ctx.fill()
        ctx.restore()


__app_export__ = SpaceUnicornApp  # pylint: disable=invalid-name
