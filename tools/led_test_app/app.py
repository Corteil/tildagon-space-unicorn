"""
Unicorn LED Test: a consumer of the badge's neopixels capability.

Finds a running provider of @neopixels/ (the Space Unicorn first), takes its
LEDs through led_owner, runs test scenes on them and hands them back, the way
any other app would. Used to test the Space Unicorn app's capability on a badge.

Buttons:
  OK (C)       take / hand back the LEDs
  RIGHT / LEFT next / previous scene (while the LEDs are held)
  UP           next provider (if more than one); while the LEDs are held:
               minimise, keeping them (the scene keeps running), so the
               Space Unicorn app can be opened to see its "LEDs in use"
  DOWN         "crash": stop this app WITHOUT handing the LEDs back
  F            hand back and exit

Install: copy app.py and metadata.json to /apps/unicorn_led_test/ on the badge.
Licence: MIT
"""
import app
import math
import time

from events.input import Buttons, BUTTON_TYPES
from system.eventbus import eventbus
from system.scheduler.events import RequestStopAppEvent

try:
    from system.capabilities.utils import get_running_apps_by_capability
except ImportError:
    get_running_apps_by_capability = None

URL = "https://tildagon.badge.emfcamp.org/capabilities/registry/neopixels/"

SCENE_MS = 5000      # each scene's suggested viewing time (scene name stays up)
FRAME_MS = 40        # ~25 fps

COLOURS8 = [(255, 0, 0), (255, 128, 0), (255, 255, 0), (0, 255, 0),
            (0, 255, 255), (0, 0, 255), (128, 0, 255), (255, 255, 255)]


def hue(h):
    """0..1 hue to an (r, g, b) tuple, full saturation."""
    h = (h % 1.0) * 6
    i = int(h)
    f = h - i
    q = int(255 * (1 - f))
    t = int(255 * f)
    return [(255, t, 0), (q, 255, 0), (0, 255, t),
            (0, q, 255), (t, 0, 255), (255, 0, q)][i % 6]


class UnicornLedTest(app.App):

    def __init__(self):
        super().__init__()
        self.button_states = Buttons(self)
        self.providers = []
        self.pi = 0
        self.held = False
        self.scene = 0
        self.t = 0
        self.frame_t = 0
        self.frames = 0
        self.write_ms = 0.0
        self.msg = ""
        self.find()

    # -- Providers ------------------------------------------------------------

    def find(self):
        if get_running_apps_by_capability is None:
            self.providers = []
            self.msg = "no capabilities module"
            return
        ps = list(get_running_apps_by_capability(URL))
        # Space Unicorn first, then anything else that provides it
        ps.sort(key=lambda p: 0 if p.__class__.__name__ == "SpaceUnicornApp" else 1)
        self.providers = ps
        self.pi = 0
        self.msg = "" if ps else "no LED providers running"

    def prov(self):
        if not self.providers:
            return None
        return self.providers[self.pi % len(self.providers)]

    def prov_name(self):
        p = self.prov()
        return p.__class__.__name__ if p else "-"

    # -- Lease ----------------------------------------------------------------

    def take(self):
        p = self.prov()
        if p is None:
            return
        if p.led_owner is None:
            p.led_owner = self
        self.held = p.led_owner is self
        if self.held:
            self.scene_start(0)
            self.msg = ""
        else:
            self.msg = "in use by " + p.led_owner.__class__.__name__

    def give_back(self):
        p = self.prov()
        if p is not None and p.led_owner is self:
            try:
                p.setup_led_group("line")
            except Exception:
                pass
            p.led_owner = None
        self.held = False

    # -- Scenes ---------------------------------------------------------------

    SCENES = ["Red", "8 colours", "Chase", "Rainbow (>15)",
              "Float purple", "ring12 dot", "mirror", "Fade"]

    def scene_start(self, n):
        p = self.prov()
        self.scene = n % len(self.SCENES)
        self.t = 0
        self.frames = 0
        self.write_ms = 0.0
        if p is None:
            return
        group = {"ring12 dot": "ring12", "mirror": "mirror"}.get(
            self.SCENES[self.scene], "line")
        try:
            if group in getattr(p, "LED_GROUPS", {}):
                p.setup_led_group(group)
        except Exception as e:
            self.msg = "group: %s" % e

    def draw_scene(self, leds):
        name = self.SCENES[self.scene]
        n = len(leds)
        t = self.t / 1000
        if name == "Red":
            leds.fill((255, 0, 0))
        elif name == "8 colours":
            for i in range(n):
                leds[i] = COLOURS8[i % 8]
        elif name == "Chase":
            k = int(t * 8)
            leds.fill((0, 0, 0))
            leds[k % n] = (0, 80, 255)
            leds[(k - 1) % n] = (0, 20, 64)
        elif name == "Rainbow (>15)":
            for i in range(n):
                leds[i] = hue(t * 0.3 + i / max(n, 1))
        elif name == "Float purple":
            leds.fill((0.4, 0, 0.2))      # the badge docs' example colours
        elif name in ("ring12 dot", "mirror"):
            leds.fill((0, 0, 0))
            leds[int(t * 4) % n] = (0, 255, 0)
        elif name == "Fade":
            v = int(127 + 127 * math.sin(t * 3))
            leds.fill((v, v // 2, 0))

    # -- App ------------------------------------------------------------------

    def pressed(self, name):
        return self.button_states.get(BUTTON_TYPES[name])

    def update(self, delta):
        b = self.button_states
        if self.pressed("CANCEL"):
            b.clear()
            self.give_back()
            eventbus.emit(RequestStopAppEvent(self))
            return
        if self.pressed("DOWN"):
            # Leave without handing back: the provider must notice we stopped
            b.clear()
            self.held = False
            eventbus.emit(RequestStopAppEvent(self))
            return
        if self.pressed("CONFIRM"):
            b.clear()
            if self.held:
                self.give_back()
                self.msg = "handed back"
            else:
                if not self.providers:
                    self.find()
                self.take()
        elif self.pressed("UP"):
            b.clear()
            if self.held:
                self.msg = "minimised, still held"
                self.minimise()
            else:
                self.find()
                if self.providers:
                    self.pi = (self.pi + 1) % len(self.providers)
        elif self.pressed("RIGHT") and self.held:
            b.clear()
            self.scene_start(self.scene + 1)
        elif self.pressed("LEFT") and self.held:
            b.clear()
            self.scene_start(self.scene - 1)

    def background_update(self, delta):
        # Frames are drawn here, so the scene keeps running while minimised
        if not self.held:
            return
        p = self.prov()
        if p is None or p.led_owner is not self:
            # Someone (the provider) took the lease away
            self.held = False
            self.msg = "lease lost"
            return
        self.t += delta
        self.frame_t += delta
        if self.frame_t < FRAME_MS:
            return
        self.frame_t = 0
        leds = p.leds
        self.draw_scene(leds)
        t0 = time.ticks_us()
        leds.write()
        ms = time.ticks_diff(time.ticks_us(), t0) / 1000
        self.write_ms = ms if not self.frames else self.write_ms * 0.9 + ms * 0.1
        self.frames += 1

    def draw(self, ctx):
        ctx.rgb(0.05, 0.06, 0.10).rectangle(-120, -120, 240, 240).fill()
        ctx.save()
        ctx.text_align = ctx.CENTER
        ctx.text_baseline = ctx.MIDDLE
        ctx.font_size = 18
        ctx.rgb(0.6, 0.7, 0.9).move_to(0, -90).text("LED TEST")
        ctx.font_size = 16
        ctx.rgb(0.85, 0.85, 0.85).move_to(0, -66).text(self.prov_name())
        p = self.prov()
        if p is not None:
            try:
                ctx.move_to(0, -46).text("%d LEDs" % len(p.leds))
            except Exception:
                pass
        if self.held:
            ctx.font_size = 26
            ctx.rgb(0.0, 0.8, 0.55).move_to(0, -8).text(self.SCENES[self.scene])
            ctx.font_size = 16
            ctx.rgb(0.85, 0.85, 0.85).move_to(0, 22).text(
                "%d frames  %.1f ms" % (self.frames, self.write_ms))
            hint = "< > scene  OK give back  UP hide"
        else:
            ctx.font_size = 24
            ctx.rgb(1.0, 0.55, 0.0).move_to(0, -8).text("not held")
            hint = "OK take  UP provider"
        if self.msg:
            ctx.font_size = 14
            ctx.rgb(0.93, 0.4, 0.3).move_to(0, 46).text(self.msg)
        ctx.font_size = 14
        ctx.rgb(0.55, 0.58, 0.65).move_to(0, 70).text(hint)
        ctx.move_to(0, 88).text("DOWN crash  F exit")
        ctx.restore()


__app_export__ = UnicornLedTest
