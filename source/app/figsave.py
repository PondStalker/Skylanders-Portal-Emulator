"""What is in a figure's save, and how to put a save back on the real figure so that it always keeps one good save.

A character keeps every save twice (two halves of the chip); the game writes the older one and then uses the newest good one.
Each half has a main part (header block + 6) and a second part (4 blocks), each with its own checksums and counter. All of it was
checked against real figures and against what the game itself wrote. The game only ever writes these 22 blocks and
block 6 of a brand-new figure; nothing else is written here either.
"""
import functools

import skydecode as k

MAIN = {0x08: (9, 0xa, 0xc, 0xd, 0xe, 0x10), 0x24: (0x25, 0x26, 0x28, 0x29, 0x2a, 0x2c)}   # header: rest of its part
SECOND = {0x11: (0x12, 0x14, 0x15), 0x2d: (0x2e, 0x30, 0x31)}
OTHER = {0x08: 0x24, 0x24: 0x08, 0x11: 0x2d, 0x2d: 0x11}
LEVELS = (0, 1000, 2200, 3800, 6000, 9000, 13000, 18200, 24800, 33000, 42700, 53900, 66600, 80800, 96500, 113700, 132400, 152600,
          174300, 197500)


# custom characters: crystal id 680-689 = element; class numbers as in the game (checked: all 10 occur in the pack's named ready-made ones)
ELEMENTS = ("Magic", "Water", "Air", "Undead", "Tech", "Fire", "Earth", "Life", "Dark", "Light")
CLASSES = (None, "Knight", "Bowslinger", "Quickshot", "Ninja", "Brawler", "Smasher", "Sorcerer", "Swashbuckler", "Sentinel", "Bazooker")


def blk(d, b):
    return bytes(d[b * 16:b * 16 + 16])


_dec = functools.lru_cache(8192)(k.decrypt)


def dec(d, b):
    return _dec(blk(d, 0), blk(d, 1), b, blk(d, b))


def enc(d, b, plain):
    return k.encrypt(blk(d, 0), blk(d, 1), b, plain)


def good(d, h, whole=False):
    """Is this part (named by its header block) complete and right? whole = also accept it only if it stands on its own (the way
    Imaginators saves); saves by older games count blocks of the rest of the half in, traps too."""
    p = dec(d, h)
    if not any(blk(d, h)):
        return False
    if h in SECOND:
        return k.crc16(b"\x06\x01" + p[2:] + b"".join(dec(d, b) for b in SECOND[h])) == p[0] | p[1] << 8
    a = [dec(d, b) for b in MAIN[h]]
    if k.crc16(p[:14] + b"\5\0") != p[14] | p[15] << 8 or k.crc16(a[0] + a[1] + a[2]) != p[12] | p[13] << 8:
        return False
    c, tail = p[10] | p[11] << 8, a[3] + a[4] + a[5]
    if k.crc16(tail + bytes(0xe0)) == c:
        return True
    if whole:
        return False
    # saved by an older game: that checksum runs on over the rest of the half (the second part doesn't count on its own then)
    return k.crc16((tail + b"".join(dec(d, b) for b in range(h + 9, h + 0x1b) if b % 4 != 3))[:0x110].ljust(0x110, b"\0")) == c


def count(d, h):
    return dec(d, h)[9 if h in MAIN else 2]


def newest(d, parts):
    """Header block of the newest good part (what the game uses), or None."""
    ok = [h for h in parts if good(d, h)]
    if len(ok) == 2:
        a, b = ok
        return a if (count(d, a) - count(d, b)) & 0xff < 0x80 else b
    return ok[0] if ok else None


def is_new(d):
    """Never used: nothing saved on it."""
    return not any(any(blk(d, h)) for h in (*MAIN, *SECOND))


def character(d):
    """Not an item, trap, vehicle or trophy."""
    t = d[16] | d[17] << 8
    return not (200 <= t < 400 or 3200 <= t < 3400 or t >= 3500)


def custom_info(d):
    """Custom characters (crystals) keep all their XP in the header; the rest of their save is laid out differently."""
    ok = []
    for h in MAIN:
        p = dec(d, h)
        if any(blk(d, h)) and k.crc16(p[:14] + b"\5\0") == p[14] | p[15] << 8 and \
                k.crc16(b"".join(dec(d, b) for b in MAIN[h][:3])) == p[12] | p[13] << 8:
            ok.append(p)
    if not ok:
        return {"level": 1, "xp": 0, "gold": 0, "name": None} if is_new(d) else None
    p = ok[-1] if len(ok) == 1 or (ok[1][9] - ok[0][9]) & 0xff < 0x80 else ok[0]
    xp = p[0] | p[1] << 8 | p[2] << 16
    return {"level": sum(xp >= x for x in LEVELS), "xp": xp, "gold": p[3] | p[4] << 8, "name": custom_name(d)}


def custom_name(d):
    """"<name> - Magic Sentinel" for a custom character that was made in the game, else None (empty crystal, no good save)."""
    t = d[16] | d[17] << 8
    if t // 10 != 68:
        return None
    best = None
    for h in MAIN:
        if not any(blk(d, h)):
            continue
        p, name = dec(d, h), b"".join(dec(d, b) for b in MAIN[h][:3])
        tail = b"".join(dec(d, b) for b in range(h + 5, h + 0x1b) if b % 4 != 3)[:0x100]
        if k.crc16(p[:14] + b"\5\0") == p[14] | p[15] << 8 and k.crc16(name) == p[12] | p[13] << 8 and k.crc16(tail) == p[10] | p[11] << 8:
            if best is None or (p[9] - best[0]) & 0xff < 0x80:
                best = p[9], name[16:48], tail
    if best is None:
        return None
    n = best[1].split(b"\0")[0].decode("utf-8", "replace")
    n = " ".join(w.capitalize() if n.isupper() else w for w in n.split() if w.isprintable())
    c = int.from_bytes(best[2][0x3c:0x3c + 0x45], "little") >> 0x1d8 & 127
    what = ELEMENTS[t - 680] + (" " + CLASSES[c] if 0 < c < len(CLASSES) else "")
    return n + " - " + what if n else what if 0 < c < len(CLASSES) else None


def info(d):
    """{level, xp, gold} of a figure dump, or None if it has no good save (or is no character: items, traps, vehicles, trophies)."""
    if not character(d):
        return None
    if (d[16] | d[17] << 8) // 10 == 68:
        return custom_info(d)
    m = newest(d, MAIN)
    if m is None:
        return {"level": 1, "xp": 0, "gold": 0} if is_new(d) else None
    p, xp = dec(d, m), 0
    xp = p[0] | p[1] << 8 | p[2] << 16
    s = newest(d, SECOND)
    if s is not None:
        q = dec(d, s)
        xp += (q[3] | q[4] << 8) + int.from_bytes(q[8:12], "little")
    return {"level": sum(xp >= x for x in LEVELS), "xp": xp, "gold": p[3] | p[4] << 8}


def same_figure(a, b):
    return bytes(a[:32]) == bytes(b[:32])


def plan(fig, save):
    """[(block, 16 bytes)] in writing order that turns the figure's save into this one. Wherever it stops, the figure has a good save.
    Raises ValueError if it can't be done safely."""
    if not same_figure(fig, save):
        raise ValueError("this save belongs to another figure")
    if not character(save) or (save[16] | save[17] << 8) // 10 == 68:
        raise ValueError("this kind of figure cant be written yet")
    if newest(save, MAIN) is None:
        raise ValueError("this save has no progress yet" if is_new(save) else "this kind of figure cant be written yet")
    if newest(fig, MAIN) is None and any(any(blk(fig, h)) for h in MAIN):
        raise ValueError("the save on the figure cant be read")
    now, out = bytearray(fig), []

    def put(b, data):
        if blk(now, b) != data:
            out.append((b, data))
            now[b * 16:b * 16 + 16] = data
    if not good(save, newest(save, MAIN), True):
        raise ValueError("this save wasnt played in Imaginators yet so theres nothing new to save")
    b6 = blk(save, 6)
    if any(b6) and not any(blk(fig, 6)):
        put(6, b6)
    first = []
    for parts in (MAIN, SECOND):
        src = newest(save, parts)
        if src is None:
            continue
        cur = newest(fig, parts)
        old = OTHER[cur] if cur is not None else OTHER[src]      # the half the figure doesn't use now goes first
        first.append((parts, src, old))
    for turn in (0, 1):
        for parts, src, old in first:
            h = old if turn == 0 else OTHER[old]
            take = h if good(save, h, True) else src            # a half that isn't good in the save gets the good one
            for b, t in zip((*parts[h], h), (*parts[take], take)):   # header last
                put(b, blk(save, t) if b == t else enc(fig, b, dec(save, t)))
    return out


def after(fig, writes):
    d = bytearray(fig)
    for b, data in writes:
        d[b * 16:b * 16 + 16] = data
    return bytes(d)
