"""PC tests for the neopixels / merged_neopixels capability in app.py.

Runs app.py under CPython with small stand-ins for the badge firmware, and a
fake hexpansion that keeps the ATtiny's 256 registers (auto-incrementing
writes, as the firmware's I2C slave does) so a frame can be decoded the way
the firmware's Direct mode would show it.

    python3 tests/test_neopixels.py

Nothing here proves behaviour on the badge.
"""
import importlib.util
import os
import sys
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP_PY = os.path.join(HERE, "..", "app.py")


# ---------------------------------------------------------------------------
# Badge firmware stand-ins
# ---------------------------------------------------------------------------

class FakeUnicorn:
    """The ATtiny85's register file at 0x40."""

    FB_SIZE = 352               # firmware 3.0: 0x20-0xFF plus 128 bytes past it

    def __init__(self):
        self.regs = bytearray(256 + 128)
        self.writes = 0
        self.shows = 0              # frames sent by CTRL_SHOW (3.0)
        self.write_sizes = []
        self.strip = []             # what the strip shows in FB mode
        self.saves = []             # (register file) at each CTRL_SAVE

    def write(self, reg, data):
        self.writes += 1
        data = bytes(data)
        self.write_sizes.append(len(data))
        for b in data:
            if reg == 0x19 and self.regs[0x0E] >= 3:     # FB_DATA port
                p = self.regs[0x17] | (self.regs[0x18] << 8)
                if p < self.FB_SIZE:
                    self.regs[0x20 + p] = b
                p += 1
                self.regs[0x17], self.regs[0x18] = p & 0xFF, p >> 8
            else:
                self.regs[reg] = b
                reg = (reg + 1) & 0xFF
        if self.regs[0x00] & 0x10:                       # CTRL_SAVE
            self.regs[0x00] &= ~0x10
            self.saves.append(bytes(self.regs[:0x50]))
        if self.regs[0x00] & 0x40:                       # CTRL_SHOW
            self.regs[0x00] &= ~0x40
            if self.regs[0x00] & 0x20:
                self.shows += 1
                self.strip = self.fb_frame()

    def fb_frame(self):
        """Decode the frame buffer as firmware 3.0's fb.h does."""
        fmt = self.regs[0x16]
        n = self.regs[0x04] | (self.regs[0x05] << 8) or 64
        cap = (self.FB_SIZE // 3, self.FB_SIZE // 2, 234)[fmt]
        fb = self.regs[0x20:0x20 + self.FB_SIZE]
        out = []
        for i in range(min(n, cap)):
            if fmt == 0:
                r, g, b = fb[3 * i:3 * i + 3]
            elif fmt == 1:
                hi, lo = fb[2 * i], fb[2 * i + 1]
                r5, g6, b5 = hi >> 3, ((hi & 7) << 3) | (lo >> 5), lo & 31
                r, g, b = (r5 << 3) | (r5 >> 2), (g6 << 2) | (g6 >> 4), (b5 << 3) | (b5 >> 2)
            else:
                k = (i // 2) * 3
                if i & 1:
                    r, g, b = fb[k + 1] & 15, fb[k + 2] >> 4, fb[k + 2] & 15
                else:
                    r, g, b = fb[k] >> 4, fb[k] & 15, fb[k + 1] >> 4
                r, g, b = r * 17, g * 17, b * 17
            out.append((r, g, b))
        return out

    def shown(self):
        """What the strip shows: a list of (r, g, b). FB mode: the last frame
        sent with CTRL_SHOW; Direct mode: the index buffer."""
        if self.regs[0x00] & 0x20:
            return self.strip
        n = self.regs[0x04] | (self.regs[0x05] << 8)
        n = n or 64
        n = min(n, 352)
        out = []
        for i in range(n):
            byte = self.regs[0x50 + (i >> 1)]
            idx = (byte >> 4) if (i & 1) else (byte & 0x0F)
            if idx == 0:
                out.append((0, 0, 0))
            else:
                base = 0x20 + idx * 3
                g, r, b = self.regs[base], self.regs[base + 1], self.regs[base + 2]
                out.append((r, g, b))
        return out


UNICORN = FakeUnicorn()
RING = [(0, 0, 0)] * 19      # tildagonos.leds: 0, ring 1-12, back 13-18
SETTINGS = {}                # the badge's settings store


class FakeI2C:
    def __init__(self, port):
        self.port = port

    def scan(self):
        return [0x40] if self.port == 2 else []

    def writeto_mem(self, addr, reg, data):
        assert addr == 0x40
        UNICORN.write(reg, data)

    def readfrom_mem(self, addr, reg, n):
        assert addr == 0x40
        return bytes(UNICORN.regs[(reg + i) & 0xFF] for i in range(n))


class FakeButtons:
    def __init__(self, app):
        self.down = set()

    def get(self, b):
        return b in self.down

    def clear(self):
        self.down = set()


class MergedNeoPixel:
    """Same behaviour as the badge's neopixel.MergedNeoPixel."""

    def __init__(self, string, indices):
        self.string = string
        self.indices = indices
        self.n = len(indices)

    def __setitem__(self, i, v):
        for led in self.indices[i]:
            self.string[led] = v

    def __getitem__(self, i):
        return self.string[self.indices[i][0]]

    def __len__(self):
        return self.n

    def fill(self, v):
        self.string.fill(v)

    def write(self):
        self.string.write()


def _event_class(name):
    def __init__(self, *args, **kwargs):
        self.args = args
        if args:
            self.port = args[0]
    return type(name, (), {"__init__": __init__})


def install_stubs():
    def mod(name, **attrs):
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        sys.modules[name] = m
        return m

    class App:
        def __init__(self):
            self.overlays = []

        def minimise(self):
            pass

    mod("app", App=App)
    mod("machine", I2C=FakeI2C)
    mod("neopixel", MergedNeoPixel=MergedNeoPixel)
    mod("micropython", native=lambda f: f, viper=lambda f: f)
    mod("events")
    mod("events.input", Buttons=FakeButtons,
        BUTTON_TYPES={k: k for k in ("UP", "DOWN", "LEFT", "RIGHT", "CONFIRM", "CANCEL")})
    mod("tildagonos", tildagonos=types.SimpleNamespace(leds=RING))
    mod("settings", get=lambda k, d=None: SETTINGS.get(k, d),
        set=lambda k, v: SETTINGS.__setitem__(k, v), save=lambda: None)
    mod("system")
    mod("system.eventbus", eventbus=types.SimpleNamespace(
        on_async=lambda *a: None, emit=lambda *a: None))
    mod("system.hexpansion")
    mod("system.hexpansion.events",
        HexpansionMountedEvent=_event_class("HexpansionMountedEvent"),
        HexpansionUnmountedEvent=_event_class("HexpansionUnmountedEvent"),
        HexpansionAppLauncherAddEvent=_event_class("HexpansionAppLauncherAddEvent"))
    mod("system.patterndisplay")
    mod("system.patterndisplay.events",
        PatternDisable=_event_class("PatternDisable"),
        PatternEnable=_event_class("PatternEnable"))
    mod("system.scheduler", scheduler=types.SimpleNamespace(apps=[]))
    mod("system.scheduler.events",
        RequestForegroundPushEvent=_event_class("RequestForegroundPushEvent"),
        RequestForegroundPopEvent=_event_class("RequestForegroundPopEvent"),
        RequestStopAppEvent=_event_class("RequestStopAppEvent"))
    if not hasattr(time, "sleep_ms"):
        time.sleep_ms = lambda ms: None
    if not hasattr(time, "ticks_ms"):
        time.ticks_ms = lambda: int(time.monotonic() * 1000)
        time.ticks_diff = lambda a, b: a - b


install_stubs()
_spec = importlib.util.spec_from_file_location("unicorn_app", APP_PY)
ua = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ua)
SCHED = sys.modules["system.scheduler"].scheduler

NEOPIXELS = "https://tildagon.badge.emfcamp.org/capabilities/registry/neopixels/"
MERGED = "https://tildagon.badge.emfcamp.org/capabilities/registry/merged_neopixels/"


def expand(cap):
    # As system.capabilities.utils.get_manifest_from_compact_app_format
    return cap.replace("@", "https://tildagon.badge.emfcamp.org/capabilities/registry/")


def fresh_device(n_leds=64, n_cols=8):
    """Reset the fake hexpansion to a running rainbow pattern."""
    UNICORN.regs[:] = bytearray(256 + 128)
    UNICORN.shows = 0
    UNICORN.strip = []
    del UNICORN.saves[:]
    del UNICORN.write_sizes[:]
    UNICORN.regs[0x00] = ua.CTRL_PAT_EN
    UNICORN.regs[0x01] = 7                 # Rainbow
    UNICORN.regs[0x02] = 10
    UNICORN.regs[0x04] = n_leds & 0xFF
    UNICORN.regs[0x05] = n_leds >> 8
    UNICORN.regs[0x06] = n_cols
    UNICORN.regs[0x07] = 30                # idle timeout
    for slot, (r, g, b) in enumerate(ua._DEFAULT_PALETTE):
        UNICORN.regs[0x20 + slot * 3:0x23 + slot * 3] = bytes((g, r, b))
    UNICORN.regs[0x10:0x13] = bytes((255, 255, 255))   # primary white


def make_app(resident=True):
    cfg = types.SimpleNamespace(port=2) if resident else None
    a = ua.SpaceUnicornApp(cfg)
    SCHED.apps.append(a)
    return a


class Consumer:
    """An app using the capability as the badge docs' example does."""

    def __init__(self):
        SCHED.apps.append(self)

    def take(self, provider):
        if provider.led_owner is None:
            provider.led_owner = self
        return provider.led_owner is self

    def release(self, provider):
        if provider.led_owner is self:
            provider.led_owner = None

    def stop(self):
        SCHED.apps.remove(self)


def tick(a, ms=60):
    a.background_update(ms)


class CapabilityTests(unittest.TestCase):

    def setUp(self):
        SCHED.apps.clear()
        fresh_device()
        self.a = make_app()

    # -- Declared and findable ---------------------------------------------

    def test_declares_both_capabilities(self):
        ids = [expand(c) for c in self.a.CAP]
        self.assertEqual(ids, [NEOPIXELS, MERGED])

    def test_contract_attributes(self):
        a = self.a
        self.assertIsNone(a.led_owner)
        self.assertEqual(a.inner_leds.n, 64)
        self.assertEqual(len(a.leds), 64)
        self.assertIn("line", a.LED_GROUPS)
        a.setup_led_group("rows")
        self.assertEqual(len(a.leds), 8)

    # -- Frames ------------------------------------------------------------

    def test_exact_colours_up_to_fifteen(self):
        a = self.a
        cols = [((i * 37) & 255, (i * 91) & 255, (i * 53 + 1) & 255) for i in range(15)]
        want = []
        for i in range(64):
            c = (0, 0, 0) if i % 16 == 15 else cols[i % 16]
            a.leds[i] = c
            want.append(c)
        a.leds.write()
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)
        self.assertEqual(UNICORN.shown(), want)

    def test_one_transaction_per_frame(self):
        a = self.a
        a.leds.fill((10, 20, 30))
        a.leds.write()                 # first frame also switches the mode
        before = UNICORN.writes
        a.leds[3] = (200, 0, 0)
        a.leds.write()
        self.assertEqual(UNICORN.writes - before, 1)

    def test_many_colours_are_approximated(self):
        a = self.a
        want = []
        for i in range(64):            # a full hue wheel: 64 different colours
            h = i * 6 * 256 // 64
            seg, x = divmod(h, 256)
            c = [(255, x, 0), (255 - x, 255, 0), (0, 255, x),
                 (0, 255 - x, 255), (x, 0, 255), (255, 0, 255 - x)][seg]
            a.leds[i] = c
            want.append(c)
        a.leds.write()
        shown = UNICORN.shown()
        self.assertTrue(all(s != (0, 0, 0) for s in shown))
        self.assertLessEqual(len(set(shown)), 15)
        worst = max(max(abs(p - q) for p, q in zip(s, w)) for s, w in zip(shown, want))
        self.assertLessEqual(worst, 160)
        mean = sum(sum(abs(p - q) for p, q in zip(s, w)) for s, w in zip(shown, want)) / 64
        self.assertLess(mean, 120)

    def test_black_is_off_and_costs_no_slot(self):
        a = self.a
        a.leds.fill((0, 0, 0))
        a.leds[5] = (1, 2, 3)
        a.leds.write()
        shown = UNICORN.shown()
        self.assertEqual(shown[5], (1, 2, 3))
        self.assertEqual(shown.count((0, 0, 0)), 63)

    def test_float_colours_and_index_rules(self):
        px = self.a.inner_leds
        px[0] = (1.0, 0.5, 0.0)        # the docs' examples use fractions
        self.assertEqual(px[0], (255, 127, 0))
        px[-1] = (300, -5, 7)
        self.assertEqual(px[63], (255, 0, 7))
        with self.assertRaises(IndexError):
            px[64] = (1, 1, 1)

    def test_brightness_scales_the_frame(self):
        a = self.a
        a.inner_leds.brightness = 0.5
        a.leds.fill((200, 100, 50))
        a.leds.write()
        self.assertEqual(UNICORN.shown()[0], (100, 50, 25))

    def test_unplugged_write_is_quiet(self):
        a = self.a
        a.connected = False
        before = UNICORN.writes
        a.leds.fill((1, 1, 1))
        a.leds.write()
        self.assertEqual(UNICORN.writes, before)

    # -- The lease -----------------------------------------------------------

    def test_handover_and_restore(self):
        a = self.a
        c = Consumer()
        self.assertTrue(c.take(a))
        a.leds.fill((255, 0, 0))
        a.leds.write()
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)
        self.assertEqual(UNICORN.regs[0x07], 0)        # no idle timeout while drawn
        self.assertTrue(a._leds_locked())

        # Tiles do nothing while locked; F still works.
        a.button_states.down = {"DOWN"}
        a.update(60)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)

        c.release(a)
        tick(a)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_PAT_EN)
        self.assertEqual(UNICORN.regs[0x01], 7)
        self.assertEqual(UNICORN.regs[0x07], 30)
        r, g, b = ua._DEFAULT_PALETTE[5]
        self.assertEqual(bytes(UNICORN.regs[0x2F:0x32]), bytes((g, r, b)))
        self.assertFalse(a._leds_locked())

    def test_provider_waits_while_lease_held(self):
        a = self.a
        c = Consumer()
        c.take(a)
        a.leds.write()
        for _ in range(50):
            tick(a)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)
        self.assertIs(a.led_owner, c)

    def test_lease_of_a_stopped_app_is_dropped(self):
        a = self.a
        c = Consumer()
        c.take(a)
        a.leds.write()
        c.stop()                       # stopped without releasing
        for _ in range(20):            # > OWNER_CHECK_MS
            tick(a)
        self.assertIsNone(a.led_owner)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_PAT_EN)

    def test_direct_mode_buffer_is_put_back(self):
        a = self.a
        a.matrix_buf[0] = 0x32
        a.output = ua.OUT_DIRECT
        a.apply_output()
        c = Consumer()
        c.take(a)
        a.leds.fill((9, 9, 9))
        a.leds.write()
        c.release(a)
        tick(a)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)
        self.assertEqual(UNICORN.regs[0x50], 0x32)

    def test_docs_example_consumer(self):
        # LEDColourApp from capabilities/registry/neopixels.md, one frame.
        a = self.a
        me = Consumer()
        strings = []
        for led_app in [a]:
            if led_app.led_owner is None:
                led_app.led_owner = me
            if led_app.led_owner is me:
                strings.append(led_app.leds)
        for string in strings:
            string.fill((0.4, 0, 0.2))
            string.write()
        self.assertEqual(UNICORN.shown()[10], (102, 0, 51))

    # -- merged_neopixels ----------------------------------------------------

    def test_groups_cover_the_strip(self):
        a = self.a
        for name in ("line", "rows", "columns", "zigzag", "ring12", "mirror"):
            leds = sorted(i for grp in a.LED_GROUPS[name] for i in grp)
            self.assertEqual(leds, list(range(64)), name)

    def test_rows_and_zigzag(self):
        a = self.a
        a.setup_led_group("rows")
        a.leds[1] = (0, 0, 255)
        a.setup_led_group("zigzag")
        self.assertEqual(a.LED_GROUPS["zigzag"][8], (15,))   # row 1 runs backwards
        a.leds.write()
        shown = UNICORN.shown()
        self.assertEqual(shown[8:16], [(0, 0, 255)] * 8)
        self.assertEqual(shown[0], (0, 0, 0))

    def test_unknown_group(self):
        with self.assertRaises(KeyError):
            self.a.setup_led_group("nope")

    def test_led_count_change_resizes(self):
        a = self.a
        a.setup_led_group("columns")
        a.tiles[ua.TILE_LEDS]._set(30)
        self.assertEqual(a.inner_leds.n, 30)
        self.assertEqual(len(a.leds), 8)          # still columns, rebuilt
        self.assertEqual(sorted(i for g in a.LED_GROUPS["columns"] for i in g),
                         list(range(30)))

    def test_capped_at_index_buffer(self):
        fresh_device(n_leds=500)
        SCHED.apps.clear()
        a = make_app()
        self.assertEqual(a.inner_leds.n, 352)

    # -- Two copies ----------------------------------------------------------

    def test_apps_copy_shares_the_resident_copy(self):
        resident = self.a
        menu = make_app(resident=False)
        self.assertEqual(menu.CAP, [])
        self.assertIs(menu.leds, resident.leds)
        c = Consumer()
        c.take(menu)
        self.assertIs(resident.led_owner, c)
        self.assertEqual(ua.SpaceUnicornApp.CAP, ["@neopixels/", "@merged_neopixels/"])

    def test_apps_copy_alone_provides(self):
        SCHED.apps.clear()
        alone = make_app(resident=False)
        self.assertEqual(alone.CAP, ["@neopixels/", "@merged_neopixels/"])
        self.assertIs(alone._host, alone)


class FirmwareVersionTests(unittest.TestCase):
    """The version marker at 0x0E/0x0F (firmware 2.1+)."""

    def setUp(self):
        SCHED.apps.clear()
        fresh_device()

    def app_with(self, major, minor):
        UNICORN.regs[0x0E] = major
        UNICORN.regs[0x0F] = minor
        return make_app()

    def test_marked_2x_is_ok(self):
        a = self.app_with(2, 1)
        self.assertEqual(a.fw_version, (2, 1))
        self.assertEqual(a.fw_status(), "ok")
        self.assertEqual(a.tiles[ua.TILE_FIRMWARE].value(), "2.1")

    def test_no_marker_is_old(self):
        a = self.app_with(0, 0)
        self.assertEqual(a.fw_status(), "old")
        self.assertEqual(a.tiles[ua.TILE_FIRMWARE].value(), "2.0 or older")

    def test_3x_is_ok(self):
        a = self.app_with(3, 0)
        self.assertEqual(a.fw_status(), "ok")

    def test_other_major_is_bad(self):
        a = self.app_with(4, 0)
        self.assertEqual(a.fw_status(), "bad")
        self.assertFalse(a._fw_warned)

    def test_capability_works_on_old_firmware(self):
        a = self.app_with(0, 0)
        c = Consumer()
        self.assertTrue(c.take(a))
        a.leds.fill((255, 0, 0))
        a.leds.write()
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)


class EightLedTests(unittest.TestCase):
    """Brian's test strip: 8 NeoPixels in a line."""

    def setUp(self):
        SCHED.apps.clear()
        fresh_device(n_leds=8, n_cols=8)
        self.a = make_app()

    def test_strip_size(self):
        self.assertEqual(self.a.inner_leds.n, 8)

    def test_every_group_covers_the_strip(self):
        for name in self.a.LED_GROUPS:
            self.a.setup_led_group(name)
            seen = set()
            for group in self.a.LED_GROUPS[name]:
                for i in group:
                    self.assertTrue(0 <= i < 8, (name, i))
                    seen.add(i)
            self.assertEqual(seen, set(range(8)), name)

    def test_ring12_on_eight_leds(self):
        self.a.setup_led_group("ring12")
        c = Consumer()
        c.take(self.a)
        for i in range(len(self.a.leds)):
            self.a.leds[i] = (i * 20, 0, 0)
        self.a.leds.write()
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)


class PackMatchesReferenceTests(unittest.TestCase):
    """The faster pack() must give exactly what the old one did."""

    def setUp(self):
        SCHED.apps.clear()
        fresh_device()
        self.a = make_app()
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import reference_pack
        self.ref = reference_pack

    def reference(self, px):
        fake = types.SimpleNamespace(n=px.n, buf=bytes(px.buf),
                                     _out=bytearray(len(px._out)),
                                     brightness=px.brightness)
        length = self.ref.reference_pack(fake)
        return bytes(fake._out[:length])

    def check(self, px, label):
        length = px.pack()
        self.assertEqual(bytes(px._out[:length]), self.reference(px), label)

    def test_random_frames(self):
        import random
        rnd = random.Random(1234)
        px = self.a.inner_leds
        for trial in range(400):
            n = rnd.choice((1, 2, 7, 8, 15, 16, 17, 33, 64, 128, 176, 351, 352))
            px.resize(n)
            kind = trial % 5
            if kind == 0:           # few colours
                cols = [tuple(rnd.randrange(256) for _ in range(3))
                        for _ in range(rnd.randrange(1, 16))]
            elif kind == 1:         # exactly 15 or 16 colours
                cols = [tuple(rnd.randrange(256) for _ in range(3))
                        for _ in range(rnd.choice((15, 16)))]
            elif kind == 2:         # many colours with black mixed in
                cols = [tuple(rnd.randrange(256) for _ in range(3))
                        for _ in range(40)] + [(0, 0, 0)] * 10
            elif kind == 3:         # dim colours, many near black / ties
                cols = [tuple(rnd.randrange(4) * 64 + rnd.randrange(2)
                              for _ in range(3)) for _ in range(30)]
            else:                   # a rainbow
                cols = None
            for i in range(n):
                if cols is None:
                    h = (i * 6 * 256 // n) + trial
                    seg, f = (h >> 8) % 6, h & 0xFF
                    px[i] = [(255, f, 0), (255 - f, 255, 0), (0, 255, f),
                             (0, 255 - f, 255), (f, 0, 255), (255, 0, 255 - f)][seg]
                else:
                    px[i] = cols[rnd.randrange(len(cols))]
            px.brightness = rnd.choice((1.0, 1.0, 0.5, 0.25, 0.0))
            self.check(px, "trial %d n %d kind %d" % (trial, n, kind))

    def test_all_black_and_single_pixel(self):
        px = self.a.inner_leds
        px.resize(10)
        px.fill((0, 0, 0))
        self.check(px, "black")
        px.resize(1)
        px[0] = (1, 2, 3)
        self.check(px, "one pixel")


class RingMirrorTests(unittest.TestCase):
    """Output "Ring": the badge's LED ring copied onto the strip."""

    def setUp(self):
        SCHED.apps.clear()
        SETTINGS.clear()
        fresh_device(n_leds=8, n_cols=8)
        RING[:] = [(0, 0, 0)] * 19
        self.a = make_app()

    def set_ring(self, cols):
        for k, c in enumerate(cols):
            RING[k + 1] = c

    def start(self):
        self.a.output = ua.OUT_RING
        self.a.apply_output()
        tick(self.a, 60)

    def test_ring_on_eight_leds(self):
        SETTINGS["pattern_brightness"] = 0.1        # Auto gain = x10
        self.a.mirror_gain = 0                      # Auto (the default is x1)
        self.set_ring([(k * 2, 0, 25 - k * 2) for k in range(12)])
        self.start()
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)
        self.assertEqual(UNICORN.regs[0x07], 0)     # no idle timeout
        want = [(min(255, ((k * 2) * 2560) >> 8), 0, min(255, ((25 - k * 2) * 2560) >> 8))
                for k in [(i * 12) // 8 for i in range(8)]]
        self.assertEqual(UNICORN.shown(), want)

    def test_ring_stretched_over_a_longer_strip(self):
        fresh_device(n_leds=24, n_cols=8)
        SCHED.apps.clear()
        self.a = make_app()
        self.a.mirror_gain = 1                      # x1
        self.set_ring([(10 * k + 5, 0, 0) for k in range(12)])
        self.start()
        shown = UNICORN.shown()
        for i in range(24):
            self.assertEqual(shown[i], (10 * (i // 2) + 5, 0, 0))

    def test_unchanged_ring_is_not_resent(self):
        self.set_ring([(200, 0, 0)] * 12)
        self.start()
        before = UNICORN.writes
        for _ in range(5):
            tick(self.a, 60)
        self.assertEqual(UNICORN.writes, before)
        RING[3] = (0, 200, 0)
        tick(self.a, 60)
        self.assertGreater(UNICORN.writes, before)

    def test_gain_setting_and_clipping(self):
        self.set_ring([(100, 30, 0)] * 12)
        self.a.mirror_gain = ua.MIRROR_GAINS.index(5)
        self.start()
        self.assertEqual(UNICORN.shown()[0], (255, 150, 0))
        tile = self.a.tiles[ua.TILE_SETTINGS]
        self.assertEqual(tile.value(), "Gain: x5")
        tile.down()
        self.assertEqual(SETTINGS[ua.SET_GAIN], ua.MIRROR_GAINS.index(2))

    def test_leaving_ring_puts_back_palette_and_timeout(self):
        fresh_device(n_leds=8, n_cols=8)
        SCHED.apps.clear()
        self.a = make_app()                         # idle timeout 30 on the device
        pal = bytes(UNICORN.regs[0x20:0x50])
        self.set_ring([(9, 99, 199)] * 12)
        self.start()
        self.assertNotEqual(bytes(UNICORN.regs[0x20:0x50]), pal)
        self.a.output = ua.OUT_PATTERN
        self.a.apply_output()
        self.assertEqual(bytes(UNICORN.regs[0x20:0x50]), pal)
        self.assertEqual(UNICORN.regs[0x07], 30)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_PAT_EN)
        self.assertFalse(SETTINGS[ua.SET_RING])

    def test_default_gain_is_x1(self):
        self.assertEqual(ua.MIRROR_GAINS[self.a.mirror_gain], 1)
        self.set_ring([(21, 3, 0)] * 12)
        self.start()
        self.assertEqual(UNICORN.shown()[0], (21, 3, 0))   # as on the ring

    def test_ring_mode_survives_a_restart(self):
        self.start()
        self.assertTrue(SETTINGS[ua.SET_RING])
        SCHED.apps.clear()
        b = make_app()
        self.assertEqual(b.output, ua.OUT_RING)

    def test_open_screen_does_not_undo_the_mirror(self):
        self.set_ring([(50, 0, 0)] * 12)
        self.start()
        self.a.update(60)                           # app's own screen open
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)

    def test_another_app_pauses_the_mirror(self):
        self.set_ring([(50, 0, 0)] * 12)
        self.start()
        c = Consumer()
        c.take(self.a)
        self.a.leds.fill((0, 0, 255))
        self.a.leds.write()
        RING[1] = (0, 50, 0)                        # ring changes meanwhile
        tick(self.a, 60)
        self.assertEqual(UNICORN.shown()[0], (0, 0, 255))   # consumer's frame stays
        c.release(self.a)
        tick(self.a, 60)                            # restore -> Ring again
        tick(self.a, 60)
        self.assertEqual(self.a.output, ua.OUT_RING)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)
        self.assertEqual(UNICORN.shown()[0][1], 50)         # green from the ring, x1


# -- LED colour types ------------------------------------------------------------

ORDERS = ("GRB", "RGB", "BRG", "RBG", "GBR", "BGR")    # firmware led_type.h, 0-5


def firmware_wire(t, rgb):
    """What firmware 2.2 sends for colour rgb with REG_LED_TYPE t (led_type.h)."""
    o = ORDERS[t & 7] if (t & 7) < 6 else "GRB"
    v = dict(zip("RGB", rgb))
    if t & 8:                                           # RGBW: white part to W
        w = min(rgb)
        v = {k: x - w for k, x in v.items()}
        return [v[c] for c in o] + [w]
    return [v[c] for c in o]


def strip_shows(wiring):
    """The colour a person sees on a strip wired `wiring` (e.g. "BRG": the
    first byte drives blue) while the hexpansion shows the Solid primary."""
    g, r, b = UNICORN.regs[0x10:0x13]
    wire = firmware_wire(UNICORN.regs[0x0B], (r, g, b))
    seen = {"R": 0, "G": 0, "B": 0}
    for k, c in enumerate(wiring):
        seen[c] = wire[k]
    return seen["R"], seen["G"], seen["B"]


NAMES = {(255, 0, 0): "Red", (0, 255, 0): "Green", (0, 0, 255): "Blue"}


class LedTypeTests(unittest.TestCase):
    """REG_LED_TYPE and the LED Type tile, with the X-mass lights' tests:
    colour orders against the firmware's bytes, and "Set colours" (light one
    wire byte at a time, say what is seen) finding every wiring."""

    def setUp(self):
        SCHED.apps.clear()
        SETTINGS.clear()
        fresh_device(n_leds=8)
        UNICORN.regs[0x0E], UNICORN.regs[0x0F] = 2, 2
        self.a = make_app()
        self.t = self.a.tiles[ua.TILE_LED_TYPE]

    def to_sub(self, sub):
        while self.t.sub != sub:
            self.t.confirm()

    def test_orders_match_the_firmware(self):
        # the app's names for 0-5 are the firmware's (led_type.h), red at full
        # lands where its letter is, as the X-mass lights' driver test
        self.assertEqual(ua.LED_ORDERS, ORDERS)
        for i, o in enumerate(ORDERS):
            self.assertEqual(firmware_wire(i, (255, 0, 0)), [255 if c == "R" else 0 for c in o], o)
        self.assertEqual(firmware_wire(0, (10, 20, 30)), [20, 10, 30])            # WS2812 GRB
        self.assertEqual(firmware_wire(8 | 1, (200, 120, 50)), [150, 70, 0, 50])  # RGBW

    def test_order_from_answers(self):
        for o in ORDERS:
            self.assertEqual(ua.order_from_answers(o[:2]), o)

    def test_set_colours_finds_every_wiring(self):
        for start in range(6):
            for wiring in ORDERS:
                with self.subTest(start=ORDERS[start], wiring=wiring):
                    self.a.led_type = start
                    UNICORN.regs[0x0B] = start
                    self.t.on_leave()
                    self.to_sub(self.t._SET)
                    self.t.down()                                   # start the questions
                    for q in range(2):
                        seen = NAMES[strip_shows(wiring)]           # one wire byte at full
                        while self.t.value() != "Seen: " + seen:
                            self.t.down()
                        self.t.confirm()
                    self.assertEqual(UNICORN.regs[0x0B], ORDERS.index(wiring))
                    self.assertEqual(self.t.value(), "Set: " + wiring)
                    self.assertEqual(strip_shows(wiring), (255, 0, 0))     # "should be red"
                    for rgb in ((0, 255, 0), (0, 0, 255), (10, 20, 30)):  # and right from now on
                        UNICORN.regs[0x10:0x13] = bytes([rgb[1], rgb[0], rgb[2]])
                        self.assertEqual(strip_shows(wiring), rgb)

    def test_set_colours_keeps_rgbw(self):
        UNICORN.regs[0x0B] = self.a.led_type = 8 | 0
        self.to_sub(self.t._SET)
        self.t.down()
        for _ in range(2):
            self.t.confirm()                                        # first choice each time
        self.assertEqual(UNICORN.regs[0x0B] & 8, 8)

    def test_order_and_type_settings(self):
        self.assertEqual(self.t.value(), "Order: GRB")
        self.t.down()
        self.assertEqual((self.t.value(), UNICORN.regs[0x0B]), ("Order: RGB", 1))
        self.t.up(); self.t.up()
        self.assertEqual((self.t.value(), UNICORN.regs[0x0B]), ("Order: BGR", 5))
        self.t.confirm()
        self.assertEqual(self.t.value(), "Type: RGB")
        self.t.down()
        self.assertEqual((self.t.value(), UNICORN.regs[0x0B]), ("Type: RGBW", 8 | 5))
        self.assertEqual(ua.led_type_name(UNICORN.regs[0x0B]), "BGRW")

    def test_test_colours_then_output_back(self):
        self.a.output = ua.OUT_PATTERN
        self.a.apply_output()
        self.to_sub(self.t._TEST)
        self.assertEqual((UNICORN.regs[0x01], strip_shows("GRB")), (1, (255, 0, 0)))
        for name, rgb in (("Green", (0, 255, 0)), ("Blue", (0, 0, 255)), ("White", (255, 255, 255))):
            self.t.down()
            self.assertEqual((self.t.value(), strip_shows("GRB")), ("Test: " + name, rgb))
        self.t.on_leave()
        self.assertEqual(UNICORN.regs[0x01], self.a.pattern)       # pattern back
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_PAT_EN)
        g, r, b = UNICORN.regs[0x10:0x13]
        self.assertEqual([r, g, b], list(self.a.prim))             # primary colour back

    def test_cancel_stops_the_questions(self):
        self.to_sub(self.t._SET)
        self.t.down()
        self.assertTrue(self.t.cancel())
        self.assertEqual(self.t.value(), "Set colours")
        self.assertEqual(UNICORN.regs[0x0B], 0)
        self.assertFalse(self.t.cancel())                          # F works as usual again

    def test_ring_mirror_waits_during_a_test(self):
        RING[:] = [(0, 0, 0)] + [(0, 0, 90)] * 12 + [(0, 0, 0)] * 6
        self.a.output = ua.OUT_RING
        self.a.apply_output()
        tick(self.a, 60)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)
        self.to_sub(self.t._TEST)
        RING[1] = (90, 0, 0)
        tick(self.a, 60)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_PAT_EN)      # test colour stays
        self.t.on_leave()
        tick(self.a, 60)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)      # mirror again
        self.assertEqual(UNICORN.shown()[0], (90, 0, 0))

    def test_older_firmware_has_no_led_type(self):
        SCHED.apps.clear()
        fresh_device()
        UNICORN.regs[0x0E], UNICORN.regs[0x0F] = 2, 1
        a = make_app()
        t = a.tiles[ua.TILE_LED_TYPE]
        self.assertIsNone(a.led_type)
        self.assertEqual(t.value(), "needs fw 2.2")
        before = UNICORN.writes
        t.down(); t.confirm(); t.up()
        self.assertEqual(UNICORN.writes, before)


# -- Frame buffer (firmware 3.0) ---------------------------------------------------

def fresh_v3(n_leds):
    fresh_device(n_leds=n_leds)
    UNICORN.regs[0x0E], UNICORN.regs[0x0F] = 3, 0
    UNICORN.regs[0x0D] = 0x03                           # CAPS: LED_TYPE + FB
    UNICORN.regs[0x1A], UNICORN.regs[0x1B] = 352 & 0xFF, 352 >> 8


def rainbow(n):
    """n colours that 16 can't hold: every pixel different."""
    return [((i * 53) & 255, (i * 97 + 40) & 255, (255 - i * 31) & 255) for i in range(n)]


class FrameBufferTests(unittest.TestCase):
    """Firmware 3.0's full-colour frame buffer, through UnicornPixels."""

    def setUp(self):
        SCHED.apps.clear()
        SETTINGS.clear()

    def draw(self, n, cols=None):
        fresh_v3(n)
        a = make_app()
        cols = cols or rainbow(n)
        for i, c in enumerate(cols):
            a.leds[i] = c
        a.leds.write()
        return a, cols

    def test_reads_the_frame_buffer_size(self):
        fresh_v3(8)
        a = make_app()
        self.assertEqual(a.fb_size, 352)
        fresh_device(8)
        UNICORN.regs[0x0E], UNICORN.regs[0x0F] = 2, 2
        SCHED.apps.clear()
        self.assertEqual(make_app().fb_size, 0)          # 2.2: no frame buffer

    def test_short_strip_is_exact_rgb888(self):
        a, cols = self.draw(8)
        self.assertEqual(a.inner_leds.fb_format(), ua.FB_RGB888)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_FB_EN)       # SHOW cleared
        self.assertEqual(UNICORN.shows, 1)
        self.assertEqual(UNICORN.shown(), cols)                  # every colour exact
        self.assertEqual(UNICORN.regs[0x07], 0)                  # no idle timeout

    def test_117_leds_exact_in_several_writes(self):
        a, cols = self.draw(117)
        self.assertEqual(a.inner_leds.fb_format(), ua.FB_RGB888)
        self.assertEqual(UNICORN.shown(), cols)
        self.assertEqual(UNICORN.shows, 1)                        # one frame, not one per write
        self.assertTrue(all(sz <= 200 for sz in UNICORN.write_sizes))

    def test_longer_strips_use_565_then_444(self):
        for n, fmt, bits in ((118, ua.FB_RGB565, (5, 6, 5)), (176, ua.FB_RGB565, (5, 6, 5)),
                             (177, ua.FB_RGB444, (4, 4, 4)), (234, ua.FB_RGB444, (4, 4, 4))):
            with self.subTest(n=n):
                SCHED.apps.clear()
                UNICORN.write_sizes.clear()
                a, cols = self.draw(n)
                self.assertEqual(a.inner_leds.fb_format(), fmt)
                shown = UNICORN.shown()
                self.assertEqual(len(shown), n)
                for got, want in zip(shown, cols):
                    for g, w, b in zip(got, want, bits):
                        self.assertEqual(g >> (8 - b), w >> (8 - b))   # top bits kept
                self.assertTrue(all(sz <= 200 for sz in UNICORN.write_sizes))

    def test_past_the_buffer_uses_16_colours(self):
        a, cols = self.draw(235)
        self.assertIsNone(a.inner_leds.fb_format())
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)
        self.assertEqual(len(UNICORN.shown()), 235)

    def test_strip_grows_past_the_buffer_while_drawing(self):
        a, cols = self.draw(100)
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_FB_EN)
        a.n_leds = 300
        UNICORN.regs[0x04], UNICORN.regs[0x05] = 300 & 0xFF, 300 >> 8
        a._leds_changed()
        a.leds.fill((0, 0, 200))
        a.leds.write()
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_IDX_EN)   # back to the index buffer
        self.assertEqual(UNICORN.shown()[0], (0, 0, 200))

    def test_brightness(self):
        fresh_v3(4)
        a = make_app()
        a.leds.fill((200, 100, 40))
        a.leds.brightness = 0.5
        a.leds.write()
        self.assertEqual(UNICORN.shown()[0], (100, 50, 20))

    def test_hand_back_restores_palette_and_pattern(self):
        fresh_v3(8)
        a = make_app()
        pal = bytes(UNICORN.regs[0x20:0x50])
        c = Consumer()
        c.take(a)
        for i, col in enumerate(rainbow(8)):
            a.leds[i] = col
        a.leds.write()
        self.assertNotEqual(bytes(UNICORN.regs[0x20:0x50]), pal)  # pixels over the palette
        c.release(a)
        tick(a, 60)
        tick(a, 60)
        self.assertEqual(bytes(UNICORN.regs[0x20:0x50]), pal)
        self.assertEqual(UNICORN.regs[0x00] & (ua.CTRL_FB_EN | ua.CTRL_PAT_EN), ua.CTRL_PAT_EN)

    def test_ring_mirror_in_full_colour(self):
        fresh_v3(12)
        a = make_app()
        a.mirror_gain = 1
        RING[:] = [(0, 0, 0)] + [(k * 20 + 1, 255 - k * 20, k) for k in range(12)] + [(0, 0, 0)] * 6
        a.output = ua.OUT_RING
        a.apply_output()
        tick(a, 60)
        self.assertEqual(UNICORN.shown(), RING[1:13])            # all 12 colours exact
        self.assertEqual(UNICORN.regs[0x00], ua.CTRL_FB_EN)

    def test_save_while_mirroring_saves_the_real_palette(self):
        fresh_v3(8)
        a = make_app()
        pal = bytes(UNICORN.regs[0x20:0x50])
        RING[:] = [(0, 0, 0)] + [(9, 99, 199)] * 12 + [(0, 0, 0)] * 6
        a.output = ua.OUT_RING
        a.apply_output()
        tick(a, 60)
        a.save_to_eeprom()
        self.assertEqual(bytes(UNICORN.regs[0x20:0x50]), pal)


class AutosaveTests(unittest.TestCase):
    """Settings reach the ATtiny's EEPROM without the Fallback tile's save."""

    def setUp(self):
        SCHED.apps.clear()
        fresh_device()
        self.a = make_app()

    def run_for(self, ms):
        for _ in range(ms // 50):
            tick(self.a, 50)

    def test_nothing_saved_while_nothing_changes(self):
        self.run_for(5000)
        self.assertEqual(UNICORN.saves, [])

    def test_led_count_saved_after_two_seconds(self):
        a = self.a
        a.n_leds = 8
        a.write_n_leds()
        self.run_for(1500)
        self.assertEqual(UNICORN.saves, [])
        self.run_for(1000)
        self.assertEqual(len(UNICORN.saves), 1)
        self.assertEqual(UNICORN.saves[0][0x04], 8)
        self.run_for(5000)
        self.assertEqual(len(UNICORN.saves), 1)   # once per change

    def test_status_shows_not_saved_then_saved(self):
        a = self.a
        self.assertIsNone(a.save_status())          # nothing to say at start
        a.n_leds = 8
        a.write_n_leds()
        self.assertEqual(a.save_status()[0], "not saved")
        self.run_for(2500)
        self.assertEqual(a.save_status()[0], "saved")
        self.run_for(2500)
        self.assertIsNone(a.save_status())          # gone again after a while

    def test_waits_while_still_changing(self):
        a = self.a
        for v in range(5):
            a.speed = 20 + v
            a.write_reg(ua.REG_SPEED, a.speed)
            self.run_for(1000)
        self.assertEqual(UNICORN.saves, [])
        self.run_for(2500)
        self.assertEqual(len(UNICORN.saves), 1)
        self.assertEqual(UNICORN.saves[0][0x02], 24)

    def test_palette_colour_saved(self):
        a = self.a
        a.palette_colours[5] = [1, 2, 3]
        a.write_palette_slot(5)
        self.run_for(2500)
        self.assertEqual(UNICORN.saves[-1][0x20 + 15:0x20 + 18], bytes((2, 1, 3)))

    def test_leaving_the_app_saves_at_once(self):
        a = self.a
        a.idle_timeout = 60
        a.write_reg(ua.REG_IDLE_TO, 60)
        tick(a, 50)
        import asyncio
        asyncio.run(a._pause(None))
        self.assertEqual(len(UNICORN.saves), 1)
        self.assertEqual(UNICORN.saves[0][0x07], 60)

    def test_not_while_another_app_draws(self):
        a = self.a
        c = Consumer()
        self.assertTrue(c.take(a))
        a.leds[0] = (255, 0, 0)
        a.leds.write()
        a.n_leds = 9   # as if changed meanwhile: must wait for the hand-back
        self.run_for(3000)
        self.assertEqual(UNICORN.saves, [])
        c.release(a)
        c.stop()
        self.run_for(3000)
        self.assertEqual(len(UNICORN.saves), 1)

    def test_save_while_mirroring_keeps_the_idle_timeout(self):
        fresh_v3(8)
        a = make_app()
        RING[:] = [(0, 0, 0)] + [(9, 99, 199)] * 12 + [(0, 0, 0)] * 6
        a.output = ua.OUT_RING
        a.apply_output()
        tick(a, 60)
        self.assertEqual(UNICORN.regs[0x07], 0)    # mirror: no idle timeout
        a.save_to_eeprom()
        self.assertEqual(UNICORN.saves[-1][0x07], 30)
        self.assertEqual(UNICORN.regs[0x07], 0)


if __name__ == "__main__":
    unittest.main()
