"""How a figure is stored: blocks >= 8 that are not sector trailers (block % 4 == 3) are AES-128-ECB with
key = MD5(block0 + block1 + bytes([block]) + a fixed text). Publicly known. AES-128 written here, checks itself at start."""
import hashlib

# ---------- AES-128 decrypt ----------
SBOX = [0] * 256
INV = [0] * 256


def _init():
    p = q = 1
    while True:
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ ((q << 1) | (q >> 7)) & 0xFF ^ ((q << 2) | (q >> 6)) & 0xFF ^ ((q << 3) | (q >> 5)) & 0xFF ^ ((q << 4) | (q >> 4)) & 0xFF
        x = (x ^ 0x63) & 0xFF
        SBOX[p] = x
        if p == 1:
            break
    SBOX[0] = 0x63
    for i in range(256):
        INV[SBOX[i]] = i


_init()


def xt(a):
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def mul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = xt(a)
        b >>= 1
    return r


def expand(key):
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rc = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [SBOX[b] for b in t]
            t[0] ^= rc
            rc = xt(rc)
        w.append([a ^ b for a, b in zip(w[i - 4], t)])
    return [sum(w[r * 4:r * 4 + 4], []) for r in range(11)]


def dec_block(rk, c):
    s = [a ^ b for a, b in zip(c, rk[10])]
    for rnd in range(9, -1, -1):
        s = [s[(i + 4 * (i % 4) * 3) % 16] if False else 0 for i in range(16)] if False else s
        # inverse shift rows
        t = [0] * 16
        for col in range(4):
            for row in range(4):
                t[((col + row) % 4) * 4 + row] = s[col * 4 + row]
        s = [INV[b] for b in t]
        s = [a ^ b for a, b in zip(s, rk[rnd])]
        if rnd:
            n = []
            for col in range(4):
                a = s[col * 4:col * 4 + 4]
                n += [mul(a[0], 14) ^ mul(a[1], 11) ^ mul(a[2], 13) ^ mul(a[3], 9),
                      mul(a[0], 9) ^ mul(a[1], 14) ^ mul(a[2], 11) ^ mul(a[3], 13),
                      mul(a[0], 13) ^ mul(a[1], 9) ^ mul(a[2], 14) ^ mul(a[3], 11),
                      mul(a[0], 11) ^ mul(a[1], 13) ^ mul(a[2], 9) ^ mul(a[3], 14)]
            s = n
    return bytes(s)


assert dec_block(expand(bytes(range(16))), bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")) == bytes.fromhex(
    "00112233445566778899aabbccddeeff"), "AES self-test failed"

CR = b" Copyright (C) 2010 Activision. All Rights Reserved. "


def decrypt(b0, b1, blk, data):
    if blk < 8 or blk % 4 == 3:
        return data
    return dec_block(expand(hashlib.md5(b0 + b1 + bytes([blk]) + CR).digest()), data)


# ---------- AES-128 encrypt ----------
def enc_block(rk, p):
    s = [a ^ b for a, b in zip(p, rk[0])]
    for rnd in range(1, 11):
        s = [SBOX[b] for b in s]
        t = [0] * 16
        for col in range(4):
            for row in range(4):
                t[col * 4 + row] = s[((col + row) % 4) * 4 + row]
        s = t
        if rnd < 10:
            n = []
            for col in range(4):
                a = s[col * 4:col * 4 + 4]
                n += [mul(a[0], 2) ^ mul(a[1], 3) ^ a[2] ^ a[3],
                      a[0] ^ mul(a[1], 2) ^ mul(a[2], 3) ^ a[3],
                      a[0] ^ a[1] ^ mul(a[2], 2) ^ mul(a[3], 3),
                      mul(a[0], 3) ^ a[1] ^ a[2] ^ mul(a[3], 2)]
            s = n
        s = [a ^ b for a, b in zip(s, rk[rnd])]
    return bytes(s)


assert enc_block(expand(bytes(range(16))), bytes.fromhex("00112233445566778899aabbccddeeff")) == bytes.fromhex(
    "69c4e0d86a7b0430d8cdb78070b4c55a"), "AES encrypt self-test failed"


def encrypt(b0, b1, blk, data):
    if blk < 8 or blk % 4 == 3:
        return data
    return enc_block(expand(hashlib.md5(b0 + b1 + bytes([blk]) + CR).digest()), data)


def crc16(data):
    c = 0xFFFF
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c
