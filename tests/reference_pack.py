"""
The Space Unicorn's frame packing as it was before the speed-up (app.py at
79ca181): frame_palette() with dicts and a sort, and pack(). Kept so the tests
can check the faster pack() gives byte-for-byte the same output.
"""

N_PX_COLOURS = 15


def clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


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


def frame_palette(buf, n):
    """Pick the palette for a frame of n pixels in buf (R, G, B bytes).

    Returns (pal, lut): pal is up to 15 colours as 0xRRGGBB, lut maps every
    non-black colour in the frame to its 1-based palette index."""
    counts = {}
    for i in range(n):
        j = 3 * i
        key = (buf[j] << 16) | (buf[j + 1] << 8) | buf[j + 2]
        if key:
            counts[key] = counts.get(key, 0) + 1

    if len(counts) <= N_PX_COLOURS:
        pal = list(counts)
        lut = {}
        for i, key in enumerate(pal):
            lut[key] = i + 1
        return pal, lut

    # Too many colours: group them by the top two bits of each channel (64
    # groups), keep the 15 groups with most pixels, each shown as the average
    # of its members; a colour in a group that wasn't kept goes to the nearest.
    groups = {}
    for key, c in counts.items():
        r = key >> 16
        g = (key >> 8) & 0xFF
        b = key & 0xFF
        gk = ((r >> 6) << 4) | ((g >> 6) << 2) | (b >> 6)
        e = groups.get(gk)
        if e is None:
            groups[gk] = [c, r * c, g * c, b * c]
        else:
            e[0] += c
            e[1] += r * c
            e[2] += g * c
            e[3] += b * c
    top = sorted(groups.items(), key=lambda kv: -kv[1][0])[:N_PX_COLOURS]
    pal = []
    group_idx = {}
    for i, (gk, e) in enumerate(top):
        c = e[0]
        pal.append(((e[1] // c) << 16) | ((e[2] // c) << 8) | (e[3] // c))
        group_idx[gk] = i + 1
    lut = {}
    for key in counts:
        gk = (((key >> 16) >> 6) << 4) | ((((key >> 8) & 0xFF) >> 6) << 2) | ((key & 0xFF) >> 6)
        idx = group_idx.get(gk)
        lut[key] = idx if idx is not None else _nearest(key, pal)
    return pal, lut


def reference_pack(self):
    """Fill the output buffer for the current frame; returns its length."""
    n = self.n
    buf = self.buf
    out = self._out
    pal, lut = frame_palette(buf, n)
    bri = int(clamp(self.brightness, 0.0, 1.0) * 256)
    for i in range(N_PX_COLOURS):
        p = pal[i] if i < len(pal) else 0
        j = 3 * i                                  # wire order G, R, B
        out[j]     = (((p >> 8) & 0xFF) * bri) >> 8
        out[j + 1] = ((p >> 16) * bri) >> 8
        out[j + 2] = ((p & 0xFF) * bri) >> 8
    base = 3 * N_PX_COLOURS
    nbytes = (n + 1) // 2
    for k in range(base, base + nbytes):
        out[k] = 0
    for i in range(n):
        j = 3 * i
        key = (buf[j] << 16) | (buf[j + 1] << 8) | buf[j + 2]
        if key:
            idx = lut[key]
            k = base + (i >> 1)
            out[k] |= (idx << 4) if (i & 1) else idx
    return base + nbytes
