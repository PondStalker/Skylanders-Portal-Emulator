"""Skylanders Portal: the PC app for the skylog GoldHEN plugin (Skylanders Imaginators on a PS4). By PondStalker.

Pick a character for Player 1 / Player 2 (Swappers: top and bottom half apart), send chests, copy real figures, back up saves.
The figures are the files in the "figures" folder next to this one (.dump or .bin, 1024 bytes each); your own can go in there too.
How it talks to the PS4 (GoldHEN's FTP, only in your own network): it writes /data/skylog/portal.txt, the plugin puts the figures on the portal:
  p1/p2 = the players (a Swapper's top half), p3 = chest, p4/p5 = P1/P2 bottom half, last line "end"
Saves are /data/skylog/figs/<name>.bin (1024-byte figures the plugin keeps up to date). A character without a save is a test: it
plays from a fresh copy (_test_p<line><a|b>.bin) and nothing is kept. Removed saves go to figs/removed, never deleted.
Real figures: the plugin puts what the game read from them in /data/skylog/real.bin; copies are figs/own_<id>_<variant>_<serial>.bin.
The window is ui/index.html in a Chrome/Edge app window, served by link.py on this PC only.
Needs only Python 3. Options: --no-window (server only), --port N
"""
import ftplib
import hashlib
import io
import json
import os
import queue
import re
import socket
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import figsave  # noqa: E402
import link  # noqa: E402
import skydecode  # noqa: E402
from link import Say  # noqa: E402

ROOT = link.MINE or next((d for d in (os.path.dirname(HERE), os.path.dirname(os.path.dirname(HERE))) if os.path.isdir(os.path.join(d, "figures"))), os.path.dirname(HERE))   # the .exe: figures and backups next to it. source/app: two up
INI = os.path.join(link.store(HERE), "settings.ini")
FIGURES = os.path.join(ROOT, "figures")        # the figure files
UI = os.path.join(HERE, "ui")
BACKUPS = os.path.join(ROOT, "backups")
LAST = os.path.join(link.store(HERE), "last_saves.json")     # how the saves looked last time, to show while the PS4 is off
FIGS = "/data/skylog/figs"
PLUGIN = (2, 82)                  # the plugin in this zip: an older one on the PS4 gets a message
PORTAL = "/data/skylog/portal.txt"
REAL = "/data/skylog/real.bin"
LOG = "/data/skylog/log.txt"
FIGREAD = "/data/skylog/figread.bin"
JOB = "/data/skylog/job"               # save to figure: job.txt + job.bin (ours), job.out + figread.bin (the plugin's answer)
RUNNING = "/mnt/sandbox"             # the PS4 keeps one folder per running app here: CUSA05158_000 = the game is on
REMOVED = FIGS + "/removed"
CHEST = 3
BOTTOM = 3                   # a player's bottom half sits in line player + 3
ALL_SLOTS = range(1, 6)
PORT = 47613


# ---------------------------------------------------------------- the figure files
def pack_folder(cfg):
    """Where the figure files are: the "figures" folder, or another one set in settings.ini ([figures] folder = ...)."""
    return cfg.get("figures", "folder", fallback="").strip() or FIGURES


SAVE = re.compile(re.escape(FIGS) + r"/[A-Za-z0-9_]{1,200}\.bin")      # the only files on the PS4 that count as a figure


def clean(part):
    return re.sub(r"^\d+[.)]\s*", "", part).strip()


def scan(pack):
    """All figure files in the folder -> list of dicts (name, game, kind, path, ps4, id, var)."""
    out, used = [], set()
    for root, _dirs, files in os.walk(pack):
        rel_dir = os.path.relpath(root, pack)
        if rel_dir.lower().startswith("card printouts"):
            continue
        for fn in files:
            if not fn.lower().endswith((".dump", ".bin")):
                continue
            bits = [] if rel_dir == "." else rel_dir.split(os.sep)
            rel = os.path.join(rel_dir, fn)
            key = re.sub(r"[^A-Za-z0-9]+", "_", os.path.splitext(rel)[0]).strip("_")[:150]
            path = os.path.join(root, fn)
            try:
                if os.path.getsize(path) != 1024:
                    continue
                with open(path, "rb") as f:
                    head = f.read(32)
            except OSError:
                continue
            if not any(head[:4]):
                continue
            if not key or key.lower() in used:                             # a name without plain letters, or the same one twice
                key = (key + "_" + hashlib.sha256(rel.encode("utf-8", "replace")).hexdigest()[:8]).strip("_")
            used.add(key.lower())
            name = " ".join(os.path.splitext(fn)[0].split())
            unreleased = "unreleased" in (name + rel_dir).lower()         # they get their own group
            name = re.sub(r" ?\(Unreleased\)", "", name)
            out.append({"name": name, "unreleased": unreleased, "game": clean(bits[0]) if bits else "",
                        "kind": " / ".join(clean(p) for p in bits[1:]), "path": path, "ps4": FIGS + "/" + key + ".bin",
                        "id": head[16] | head[17] << 8, "var": head[28] | head[29] << 8, "uid": head[:4].hex()})
    out.sort(key=lambda e: (natural(e["name"]), e["game"]))
    return out


# Not usable in Imaginators on a PS4:
# - Trap Team traps: need a portal with a trap slot (the Imaginators portal has none)
# - Donkey Kong / Bowser and their vehicles: Nintendo consoles only
NINTENDO = {"hammer slam bowser", "dark hammer slam bowser", "turbo charge donkey kong", "dark turbo charge donkey kong",
            "clown cruiser", "dark clown cruiser", "barrel blaster", "dark barrel blaster"}


def premade(e):
    """Custom characters other people made: not shown."""
    return e["id"] // 10 == 68 and "Premade" in e["kind"]


def usable(e):
    return not premade(e) and not e["kind"].startswith("Traps") and e["name"].lower() not in NINTENDO


def is_chest(e):
    return e["game"] == "Imaginators" and e["kind"].startswith("Magic Items / Chests")


def natural(text):
    return [(0, int(t), "") if t.isdigit() else (1, 0, t.lower()) for t in re.split(r"(\d+)", text) if t]


def join_swappers(entries):
    """Swappers are two dumps ("<name> Top" / "<name> Bottom"): make one list entry per pair."""
    halves, out = {}, []
    for e in entries:
        m = re.match(r"(.+) (Top|Bottom)$", e["name"]) if e["id"] // 1000 in (1, 2) else None
        if m:
            where = "own" if e.get("own") else os.path.dirname(e["path"])
            halves.setdefault((where, m.group(1)), {})[m.group(2).lower()] = e
        else:
            out.append(e)
    for (_where, name), h in halves.items():
        if len(h) != 2:
            out.extend(h.values())
            continue
        for half in ("top", "bottom"):
            h[half]["half"], h[half]["swapper"] = half, name
        t = h["top"]
        out.append({"name": name, "game": t["game"], "kind": t["kind"], "id": t["id"], "var": t["var"], "ps4": t["ps4"] + "+",
                    "top": t, "bottom": h["bottom"], "own": t.get("own", False)})
    out.sort(key=lambda e: (natural(e["name"]), e["game"]))
    return out


def parts(e):
    """The dump(s) behind a list entry: one for a normal character, top + bottom for a Swapper."""
    return [e["top"], e["bottom"]] if "top" in e else [e]


# groups for the list on the left. (key, title); the figure ids come from the pack's own folders
GROUPS = [("sensei", "Senseis"), ("blank", "Custom: blank crystals"), ("unreleased", "Unreleased"), ("swap", "Swappers"),
          ("giant", "Giants"), ("trap", "Trap Masters"), ("super", "SuperChargers"), ("mini", "Minis"),
          ("normal", "Other characters"), ("vehicle", "Vehicles"), ("item", "Magic items + levels")]


def group_entries(entries):
    def ids(game, *kinds):
        return {e["id"] for e in entries if e["game"] == game and e["kind"].split(" / ")[0] in kinds}
    by_id = [("sensei", ids("Imaginators", "Senseis", "Villain Senseis")), ("giant", ids("Giants", "Giants")),
             ("trap", ids("Trap Team", "Trap Masters")), ("super", ids("SuperChargers", "SuperChargers")),
             ("mini", ids("Trap Team", "Minis")), ("vehicle", ids("SuperChargers", "Vehicles")),
             ("item", {e["id"] for e in entries if e["kind"].startswith("Magic Items")})]
    for e in entries:
        if "top" in e or "half" in e:
            e["group"] = "swap"
        elif e.get("unreleased"):
            e["group"] = "unreleased"
        elif "Creation Crystals" in e["kind"]:
            e["group"] = "blank"
        else:
            e["group"] = next((g for g, s in by_id if e["id"] in s), "normal")


KIND = {"Senseis": "Sensei", "Villain Senseis": "Villain Sensei", "In-Game Variant Senseis": "Sensei variant",
        "In-Game Variant Villain Senseis": "Villain Sensei variant", "Chase Variants": "Chase variant", "In-Game Variants": "Variant",
        "In-Game Variant SuperChargers": "Variant", "In-Game Variant Vehicles": "Variant", "LightCores": "LightCore",
        "Trap Masters": "", "Giants": "", "Minis": "", "SuperChargers": "", "Vehicles": "", "Swappers": "", "Figures": ""}


def short_kind(e):
    """The small grey line under a name."""
    bits = e["kind"].split(" / ")
    if bits[0] == "Creation Crystals":
        label = {"Elements": bits[-1] + " crystal"}.get(bits[1], "Legendary crystal" if
                 bits[1] == "Legendaries" else bits[1] + " crystal")
    elif bits[0] == "Magic Items":
        label = "Level" if "Adventure" in e["kind"] else "Magic item"
    else:
        label = KIND.get(bits[0], re.sub(r" \(.*\)", "", bits[0]))
    return " \u00b7 ".join(x for x in (e["game"], label) if x)


# ---------------------------------------------------------------- real figures (plugin's real.bin)
def sector_key(uid, sector):
    """Key A of a sector from the figure's serial (checked against all 927 dumps in the pack)."""
    if sector == 0:
        return bytes.fromhex("4b0b20107ccb")
    r = 2 * 2 * 3 * 1103 * 12868356821
    for x in uid + bytes([sector]):
        r ^= x << 40
        for _ in range(8):
            r = ((r << 1) ^ 0x42f0e1eba9ea3693 if r & 0x800000000000 else r << 1) & 0xffffffffffff
    return r.to_bytes(6, "little")


def complete_dump(img, seen):
    """1024 bytes + set of blocks the game read -> full dump (key blocks rebuilt, never-read blocks stay 0)."""
    d = bytearray(img)
    for b in range(64):
        if b % 4 == 3:
            tail = bytes(d[b * 16 + 6:b * 16 + 16]) if b in seen else \
                bytes.fromhex("ff078069000000000000" if b == 3 else "7f0f0869000000000000")
            d[b * 16:b * 16 + 16] = sector_key(bytes(d[:4]), b // 4) + tail
    return bytes(d)


def check_dump(d, seen=frozenset(range(64))):
    """'' if the figure's own checksums are right, else what is wrong."""
    need = {0, 1, 2, 4, 0x22, 0x3e, 0x08, 0x24}
    if not need <= set(seen):
        return "the game hasnt read all of it yet"
    if d[0] ^ d[1] ^ d[2] ^ d[3] != d[4]:
        return "the serial number looks wrong"
    if skydecode.crc16(d[:30]) != d[30] | d[31] << 8:
        return "the header looks wrong"

    def dec(b):
        return skydecode.decrypt(d[:16], d[16:32], b, d[b * 16:b * 16 + 16])
    if not any(d[0x80:0x90]) and not any(d[0x240:0x250]):
        return ""                                         # brand new figure: nothing saved on it yet
    good = []
    for st in (0x08, 0x24):
        h = dec(st)
        if {st + 1, st + 2, st + 4} <= set(seen) and skydecode.crc16(h[:14] + b"\5\0") == h[14] | h[15] << 8 and \
                skydecode.crc16(dec(st + 1) + dec(st + 2) + dec(st + 4)) == h[12] | h[13] << 8:
            good.append(st)
    return "" if good else "the save data looks wrong"


def parse_real(raw):
    """real.bin -> list of {idx, here, seen, img}."""
    if raw[:8] != b"SKYREAL1" or (len(raw) - 8) % 1040:
        return []
    out = []
    for o in range(8, len(raw), 1040):
        bits = raw[o + 8:o + 16]
        out.append({"idx": raw[o], "here": bool(raw[o + 1]), "img": raw[o + 16:o + 1040],
                    "seen": {b for b in range(64) if bits[b >> 3] >> (b & 7) & 1}})
    return out


# ---------------------------------------------------------------- PS4 (FTP)
def plain(name):
    """A name that fits in one line of portal.txt."""
    return "".join(c for c in name if c.isprintable() and c != "|")[:60]


class PS4:
    def __init__(self, where):
        self.link, self.checked = where, False      # checked: it really is a PS4

    def connect(self):
        if not self.link.on:
            raise Say("Connect to your PS4 first")
        self.checked = False
        f = link.open_ftp(self.link.host, self.link.port)
        try:
            if not link.is_ps4(f):
                raise Say("Something answered at %s but its not a PS4 with GoldHEN" % self.link.host)
        except Exception:
            f.close()
            raise
        self.checked = True
        return f

    def list_saves(self, f):
        return {FIGS + "/" + n for n in link.names(f, FIGS) if re.fullmatch(r"[A-Za-z0-9_]{1,200}\.bin", n) and not n.startswith("_test_")}

    @staticmethod
    def read(f, path):
        return link.read(f, path)

    def read_portal(self, f):
        try:
            text = self.read(f, PORTAL).decode("utf-8", "replace")
        except ftplib.error_perm:
            return {}
        cur = {}
        for line in text.splitlines():
            m = re.match(r"p([1-5])=([^|]*)\|?(.*)", line)
            if m:
                cur[int(m.group(1))] = (m.group(2), plain(m.group(3))) if SAVE.fullmatch(m.group(2)) else None
        return cur

    @staticmethod
    def mkdirs(f):
        for d in (FIGS, REMOVED):
            try:
                f.mkd(d)
            except ftplib.error_perm:
                pass

    @staticmethod
    def exists(f, path):
        try:
            f.size(path)
            return True
        except ftplib.error_perm:
            return False

    @staticmethod
    def blank(e):
        with open(e["path"], "rb") as src:
            data = src.read()
        if len(data) != 1024:
            raise RuntimeError("%s isnt a real Skylanders dump (has to be 1024 bytes)" % e["name"])
        return data

    def game_running(self, f):
        return any(n.startswith("CUSA05158_") for n in link.names(f, RUNNING))

    @staticmethod
    def log_size(f):
        f.voidcmd("TYPE I")
        try:
            return f.size(LOG) or 0
        except ftplib.error_perm:
            return 0

    @staticmethod
    def log_from(f, pos):
        return link.read(f, LOG, 8 << 20, pos)

    def write_portal(self, f, slots):
        lines = []
        for k in ALL_SLOTS:
            v = slots.get(k)
            lines.append("p%d=%s|%s" % (k, v["path"], plain(v["entry"]["name"])[:52] + (" (test)" if v["test"] else "")) if v else "p%d=none" % k)
        text = ("\n".join(lines) + "\nend\n").encode("utf-8")
        f.storbinary("STOR " + PORTAL, io.BytesIO(text))
        if self.read(f, PORTAL) != text:
            raise RuntimeError("the PS4 didnt save it right")

    def put_away(self, f, path):
        """Moves a save into figs/removed (nothing is deleted)."""
        base = os.path.basename(path)[:-4]
        n, dst = 1, REMOVED + "/" + base + ".bin"
        while self.exists(f, dst):
            n += 1
            dst = REMOVED + "/%s_%d.bin" % (base, n)
        f.rename(path, dst)


# ---------------------------------------------------------------- the app's brain (one job at a time, in order)
class Core:
    def __init__(self, ini=INI):
        self.cond, self.rev = threading.Condition(), 0
        self.link = link.Link(ini, self.changed)      # the connect screen
        self.link.go = self.new_address
        self.cfg = self.link.cfg
        if not self.cfg.has_section("state"):
            self.cfg.add_section("state")
        self.ps4 = PS4(self.link)
        self.folder = pack_folder(self.cfg)
        everything = [e for e in scan(self.folder) if usable(e)]
        self.names = {}
        for e in everything:
            self.names.setdefault((e["id"], e["var"]), []).append(e)
            self.names.setdefault(e["id"], []).append(e)
        self.chests = sorted((e for e in everything if is_chest(e)), key=lambda e: natural(e["kind"] + " " + e["name"]))
        self.list = join_swappers([e for e in everything if not is_chest(e)])
        group_entries(self.list)
        self.group_of = {e["id"]: e["group"] for e in self.list if e["group"] != "unreleased"}
        self.own = []
        self.by_ps4 = {e["ps4"]: e for e in everything}
        for n, e in enumerate(self.list):
            e["key"] = "c%d" % n
        self.saves = set()
        self.infos, self.live = {}, {}        # save file -> level + gold; save file -> when it was last on the portal
        self.slots = {k: None for k in ALL_SLOTS}
        self.real, self.real_seen = [], None
        self.real_on = []                     # real characters on the portal now, in the order the game counts players
        self.online = None                    # None = not tried yet
        self.game = False                     # is the portal on in the game (real one hooked, or the pretend one accepted)?
        self.log_pos, self.log_rest = None, b""
        self.left = {}                                # save file -> when it was taken off
        self.fig, self.fig_raw = {"state": "none"}, None      # save to figure: what the window shows, the figure as it is now
        self.busy = 0
        self.msg = {"n": 0, "text": "", "kind": "ok"}
        self.tell_old = False           # an older plugin was seen: say so at the next chance
        self.jobs = queue.Queue()
        self.loaded, self.last = False, None  # has this start seen the PS4 yet? / what LAST holds
        self.recall()
        threading.Thread(target=self._worker, daemon=True).start()

    # ---------- saves while the PS4 is off ----------
    def recall(self):
        try:
            with open(LAST, encoding="utf-8") as f:
                last = json.load(f)
            infos = {p: i for p, i in last.items() if SAVE.fullmatch(p) and
                     (i is None or isinstance(i, dict) and all(type(i.get(k)) is int for k in ("level", "xp", "gold")) and isinstance(i.get("name", ""), (str, type(None))))}
        except (OSError, ValueError, AttributeError):
            return
        self.set_saves(set(infos))
        self.infos = {p: i for p, i in infos.items() if i}

    def remember(self):
        """Only after this start really saw the PS4, and only when something changed."""
        now = {p: self.infos.get(p) for p in sorted(self.saves)}
        if not self.loaded or now == self.last:
            return
        try:
            with open(LAST + ".tmp", "w", encoding="utf-8") as f:
                json.dump(now, f, indent=1)
            os.replace(LAST + ".tmp", LAST)
            self.last = now
        except OSError as ex:
            print("remember:", repr(ex))

    # ---------- jobs ----------
    def new_address(self):
        self.online = None
        self.ps4.checked = False
        self.job(self.do_load)

    def changed(self):
        with self.cond:
            self.rev += 1
            self.cond.notify_all()

    def say(self, text, kind="ok"):
        if not text and self.tell_old:
            text, kind, self.tell_old = 'Plugin is outdated, check your zip and replace the old version', "warn", False
        self.msg = {"n": self.msg["n"] + 1, "text": text, "kind": kind}

    def job(self, fn, *args):
        with self.cond:
            self.busy += 1
        self.jobs.put((fn, args))
        self.changed()

    def look(self):
        """Quiet look at the game: the window hears about it only when something changed."""
        self.jobs.put((None, ()))

    def _worker(self):
        while True:
            fn, args = self.jobs.get()
            if fn is None:
                was = self.online, self.game, self.infos.copy(), self.real_on, self.msg["n"]
                try:
                    with self.ftp() as f:
                        self.look_game(f)
                        self.look_infos(f)
                        self.look_real(f)
                    if self.tell_old:
                        self.say("")
                    self.remember()
                except Exception as ex:
                    self.online = self.game = False
                    self.real_on = []
                    self.link.down()
                    print("ftp:", repr(ex))
                if was != (self.online, self.game, self.infos, self.real_on, self.msg["n"]):
                    self.changed()
                self.jobs.task_done()
                continue
            try:
                fn(*args)
                self.remember()
            except Say as ex:
                if self.ps4.checked or not self.link.on:
                    self.say(str(ex), "warn")
                else:                                           # it isn't a PS4
                    self.online = False
                    self.link.down(str(ex))
            except (OSError, EOFError, ftplib.Error) as ex:
                self.online, self.game, self.real_on = False, False, []
                self.link.down()
                if fn not in (self.do_load, self.do_real):      # for those the label at the top is enough
                    self.say("Didnt work, the PS4 is off", "err")
                print("ftp:", repr(ex))
            except Exception as ex:
                if self.link.busy:
                    self.online = False
                    self.link.down()
                self.say("Didnt work: %s" % ex, "err")
                print("error:", repr(ex))
            with self.cond:
                self.busy -= 1
            self.changed()
            self.jobs.task_done()

    class _Ftp:
        def __init__(self, core):
            self.core = core

        def __enter__(self):
            self.f = self.core.ps4.connect()
            self.core.online = True
            self.core.link.up()
            return self.f

        def __exit__(self, *_):
            try:
                self.f.quit()
            except (OSError, EOFError, ftplib.Error):
                pass

    def ftp(self):
        return self._Ftp(self)

    # ---------- entries ----------
    def find(self, key):
        for e in self.list + self.own:
            if e["key"] == key:
                return e
        raise Say("Pick someone first")

    def name_of(self, tid, var):
        """Pack name for a real figure (Air Angel 0..6 all have the same id -> "Air Angel")."""
        exact = self.names.get((tid, var))
        es = exact or self.names.get(tid)
        if not es:
            return "Unknown figure %d" % tid, None
        e = min(es, key=lambda x: (len(x["name"]), x["name"]))
        return (re.sub(r" \d+$", "", e["name"]) if len(es) > 1 else e["name"]), e

    def called(self, e):
        """Name to show: a saved custom character goes by its own name (<name> - Magic Sentinel), not by its crystal's."""
        i = self.infos.get(e["ps4"]) if e.get("ps4") else None
        return i and i.get("name") or e["name"]

    def set_saves(self, saves):
        self.saves = saves
        own = []
        for p in sorted(saves):
            m = re.match(r"own_(\d+)_([0-9a-f]{4})_([0-9a-f]{8})\.bin$", os.path.basename(p))
            if not m:
                continue
            tid, var = int(m.group(1)), int(m.group(2), 16)
            name, like = self.name_of(tid, var)
            own.append({"name": name, "game": like["game"] if like else "", "kind": "", "path": None, "ps4": p, "id": tid,
                        "var": var, "uid": m.group(3), "own": True, "key": "o" + os.path.basename(p)[4:-4]})
        for e in own:
            self.by_ps4[e["ps4"]] = e
        self.own = join_swappers(own)
        for e in self.own:
            e.setdefault("key", "o" + os.path.basename(e["top"]["ps4"])[4:-4] if "top" in e else "")
            e["group"] = self.group_of.get(e["id"], "swap" if "top" in e or e["id"] // 1000 in (1, 2) else "normal")
        keep = {p: v for p, v in self.by_ps4.items() if not v.get("own") or p in saves}
        self.by_ps4 = keep

    def read_infos(self, f, again=()):
        """Level + gold of every save: reads new ones and the ones in again."""
        self.infos = {p: i for p, i in self.infos.items() if p in self.saves}
        for p in self.saves:
            if p in self.infos and p not in again:
                continue
            try:
                d = self.ps4.read(f, p)
            except ftplib.error_perm:
                continue
            if len(d) == 1024:
                self.infos[p] = figsave.info(d)

    def look_infos(self, f):
        """Saves change while you play: look again at the ones on the portal, and a bit longer after they came off."""
        now = time.time()
        for v in self.slots.values():
            if v and not v["test"]:
                self.live[v["path"]] = now
        self.live = {p: t for p, t in self.live.items() if now - t < 15}
        if self.live:
            self.read_infos(f, self.live)

    def look_real(self, f):
        """Which real characters are on the real portal (from the plugin's real.bin; none while the game sleeps)."""
        on = []
        if self.game:
            try:
                figs = parse_real(self.ps4.read(f, REAL))
            except ftplib.error_perm:
                figs = []
            for r in sorted(figs, key=lambda r: r["idx"]):
                if not r["here"] or not {0, 1} <= r["seen"]:
                    continue
                d = complete_dump(r["img"], r["seen"])
                if not figsave.character(d):
                    continue
                tid = d[16] | d[17] << 8
                name, i = self.name_of(tid, d[28] | d[29] << 8)[0], figsave.info(d)
                twin = next((x for x in on if {x["id"] // 1000, tid // 1000} == {1, 2} and not x["both"]), None)
                if twin:                                      # a real Swapper is two figures
                    twin.update(name=twin["name"] + " + " + name, both=True)
                else:
                    on.append({"id": tid, "name": i and i.get("name") or name, "info": [i["level"], i["gold"]] if i else None, "both": False})
        self.real_on = on

    # ---------- jobs: PS4 ----------
    def do_load(self):
        with self.ftp() as f:
            saves, cur = self.ps4.list_saves(f), self.ps4.read_portal(f)
            self.look_game(f)
            self.look_real(f)
            self.set_saves(saves)
            self.read_infos(f, saves)
        self.loaded = True
        for k in ALL_SLOTS:
            v = cur.get(k)
            self.slots[k] = None
            if v:
                e = self.by_ps4.get(v[0])
                test = e is None
                if test:
                    e = self.by_ps4.get(self.cfg["state"].get(os.path.basename(v[0]), ""))
                if e is None:
                    e = {"name": v[1].replace(" (test)", "") or "Unknown", "ps4": "", "path": None, "key": "", "id": 0}
                self.slots[k] = {"path": v[0], "entry": e, "test": test}
        self.say("")                                          # back to "Portal is awake" / "Portal is sleeping..."

    def look_game(self, f):
        """Sets self.game from the list of running apps and the plugin's log (only the new part is read)."""
        size = self.ps4.log_size(f)
        if not self.ps4.game_running(f):
            self.game, self.log_pos, self.log_rest = False, size, b""
            return
        if self.log_pos is None or size < self.log_pos:       # first look, or a new log: the last part is enough
            self.game, self.log_pos, self.log_rest = False, max(0, size - 4000000), b""
        if size - self.log_pos > 4000000:                     # a lot happened while we weren't looking: again the last part
            self.log_pos, self.log_rest = size - 4000000, b""
        if size == self.log_pos:
            return
        new = self.ps4.log_from(f, self.log_pos)
        self.log_pos += len(new)
        text = self.log_rest + new
        self.log_rest = text[text.rfind(b"\n") + 1:][-4000:]   # a line that isn't finished yet: look at it again next time
        start = text.rfind(b"=== skylog ")                    # the plugin's first line = the game was started again
        if start >= 0:
            self.game, text = False, text[start:]
            old = re.match(rb"=== skylog (\d+)\.(\d+) start", text)
            self.tell_old = bool(old) and (int(old[1]), int(old[2])) < PLUGIN
        if re.search(rb"pretend portal accepted|worker: done, (\d+)/\1 hooks| Q block=", text):
            self.game = True

    def send(self, f, new, fresh=()):
        self.ps4.mkdirs(f)
        for k in fresh:
            f.storbinary("STOR " + new[k]["path"], io.BytesIO(self.ps4.blank(new[k]["entry"])))
        self.ps4.write_portal(f, new)
        stay = {v["path"] for v in new.values() if v}
        self.left.update({v["path"]: time.monotonic() for v in self.slots.values() if v and v["path"] not in stay})
        self.slots = new

    def test_slot(self, slot, e):
        """A fresh blank copy in a test file; two names per slot so the plugin always sees a change."""
        cur = self.slots[slot]
        letter = "b" if cur and cur["path"].endswith("_test_p%da.bin" % slot) else "a"
        path = "%s/_test_p%d%s.bin" % (FIGS, slot, letter)
        self.cfg["state"][os.path.basename(path)] = e["ps4"]
        self.link.save()
        return {"path": path, "entry": e, "test": True}

    def do_put(self, k, key, half):
        """Character on player k. Swapper: both halves, or only its top / bottom half."""
        e = self.find(key)
        if half and "top" not in e:
            raise Say("%s isnt a swapper" % e["name"])
        new = dict(self.slots)
        if half:
            want = {k if half == "top" else k + BOTTOM: e[half]}
            if half == "bottom" and new[k] and "half" not in new[k]["entry"]:
                new[k] = None                  # a normal character can't wear a bottom half
        elif "top" in e:
            want = {k: e["top"], k + BOTTOM: e["bottom"]}
        else:
            want = {k: e}
            new[k + BOTTOM] = None
        o = 3 - k
        for x in want.values():
            if any(v and v["entry"] is x for v in (self.slots[o], self.slots[o + BOTTOM])):
                raise Say("%s is already on Player %d" % (self.called(x), o))
            # 49 pairs in the pack carry the same serial number: the game can't tell those apart
            twin = next((v for v in (self.slots[o], self.slots[o + BOTTOM]) if v and v["entry"].get("uid") == x["uid"]), None)
            if twin:
                raise Say("%s and %s have the same serial number so they cant be on together. Pick someone else"
                          % (self.called(x), self.called(twin["entry"])))
        fresh = []
        for slot, x in want.items():
            if x["ps4"] in self.saves:
                new[slot] = {"path": x["ps4"], "entry": x, "test": False}
            else:
                new[slot] = self.test_slot(slot, x)
                fresh.append(slot)
        with self.ftp() as f:
            self.send(f, new, fresh)
        text = "%s is on Player %d%s" % (" + ".join(self.called(x) for x in want.values()), k, " (test, not saved)" if fresh else "")
        if half and not new[k + BOTTOM if half == "top" else k]:
            text += ". Now pick the %s" % ("bottom" if half == "top" else "top")
        if k == 2 and not (new[1] or new[1 + BOTTOM] or self.real_on):
            text += ". Waiting for someone on Player 1"
        self.say(text)

    def do_none(self, k):
        new = dict(self.slots)
        for s in ((k,) if k == CHEST else (k, k + BOTTOM)):
            new[s] = None
        with self.ftp() as f:
            self.send(f, new)
        self.say("Chest is off" if k == CHEST else "Player %d is empty" % k)

    def do_chest(self, i):
        if not self.chests:
            raise Say("No chests in your figures folder")
        e = self.chests[i % len(self.chests)]
        new = dict(self.slots)
        new[CHEST] = self.test_slot(CHEST, e)          # always a fresh, unopened copy
        with self.ftp() as f:
            self.send(f, new, (CHEST,))
        self.say("Sent %s" % e["name"])

    def do_create(self, key):
        e = self.find(key)
        missing = [x for x in parts(e) if x["ps4"] not in self.saves]   # a Swapper gets one save per half
        if not missing:
            raise Say("%s already has a save" % self.called(e))
        new, running = dict(self.slots), False
        with self.ftp() as f:
            self.ps4.mkdirs(f)
            for x in missing:
                if self.ps4.exists(f, x["ps4"]):
                    raise Say("%s already has a save. Hit Refresh" % x["name"])
                k = next((k for k, v in self.slots.items() if v and v["test"] and v["entry"] is x), None)
                data = self.ps4.read(f, self.slots[k]["path"]) if k else self.ps4.blank(x)
                if len(data) != 1024:
                    raise RuntimeError("the test file came back broken")
                f.storbinary("STOR " + x["ps4"], io.BytesIO(data))
                if k:
                    new[k] = {"path": x["ps4"], "entry": x, "test": False}
                    running = True
            if running:     # switch the running test over to the new save (it goes off and back on once)
                self.send(f, new)
            self.set_saves(self.ps4.list_saves(f))
            self.read_infos(f, [x["ps4"] for x in missing])
        self.say("Saved %s%s. Saves by itself from now on" % (self.called(e), " with the progress so far" if running else ""))

    def do_remove(self, key):
        e = self.find(key)
        title = self.called(e)
        have = [x for x in parts(e) if x["ps4"] in self.saves]
        if not have:
            raise Say("%s has no save" % e["name"])
        self.not_in_use(have)
        with self.ftp() as f:
            self.ps4.mkdirs(f)
            for x in have:
                self.ps4.put_away(f, x["ps4"])
            self.set_saves(self.ps4.list_saves(f))
        self.say("%s: save moved to the 'removed' folder on the PS4 (not deleted)" % title)

    def not_in_use(self, entries):
        for k, v in self.slots.items():
            if v and not v["test"] and any(v["path"] == x["ps4"] for x in entries):
                p = (k - 1) % BOTTOM + 1
                raise Say("%s is on Player %d. Take it off first" % (self.called(v["entry"]), p))
        wait = max([self.left.get(x["ps4"], 0) for x in entries] + [0]) + 2.5 - time.monotonic()
        if wait > 0:
            time.sleep(wait)

    # ---------- jobs: real figures ----------
    def do_real(self):
        with self.ftp() as f:
            try:
                raw = self.ps4.read(f, REAL)
            except ftplib.error_perm:
                raw = None
        self.real = []
        self.real_seen = raw is not None
        for r in parse_real(raw or b""):
            d = complete_dump(r["img"], r["seen"])
            tid, var = d[16] | d[17] << 8, d[28] | d[29] << 8
            name, like = self.name_of(tid, var)
            path = "%s/own_%d_%04x_%s.bin" % (FIGS, tid, var, d[:4].hex())
            self.real.append({"idx": r["idx"], "here": r["here"], "name": figsave.custom_name(d) or name, "data": d, "path": path,
                              "problem": check_dump(d, r["seen"]), "chest": bool(like and is_chest(like))})

    def do_copy(self, path):
        r = next((x for x in self.real if x["path"] == path), None)
        if not r:
            raise Say("Put the figure back on the portal")
        if r["problem"]:
            raise Say("Cant copy %s yet: %s. Lift it and put it back" % (r["name"], r["problem"]))
        self.not_in_use([{"ps4": path}])
        with self.ftp() as f:
            self.ps4.mkdirs(f)
            old = self.ps4.exists(f, path)
            if old:
                self.ps4.put_away(f, path)
            f.storbinary("STOR " + path, io.BytesIO(r["data"]))
            if self.ps4.read(f, path) != r["data"]:
                raise RuntimeError("the copy didnt save right on the PS4")
            self.set_saves(self.ps4.list_saves(f))
            self.read_infos(f, [path])
        self.say("Copied your %s%s. Its in My figures" % (r["name"], " (the old copy went to 'removed')" if old else ""))

    # ---------- jobs: save to figure ----------
    FIGTEXT = {"needs the real portal": "The game is using the fake portal. Plug in the real one and restart the game",
               "not ready yet": "The portal isnt awake yet. Wait a bit and try again",
               "more than one real figure on the portal": "Leave only this 1 figure on the portal. For a swapper do one half at a time",
               "no real figure on the portal": "Theres no real figure on the portal",
               "another figure is on the portal now": "Thats a different figure now. Check it first",
               "the figure was lifted": "The figure got lifted. Put it back and try again",
               "the game is still busy with the figure": "The game is still busy with the figure. Wait a few secs and try again",
               "waited too long": "That took over 3 minutes so the game got the figure back. Try again"}

    def show_fig(self, **k):
        self.fig = k
        self.changed()

    def job_out(self, f):
        try:
            text = self.ps4.read(f, JOB + ".out").decode("utf-8", "replace")
        except ftplib.error_perm:
            return {}
        return dict(x.split("=", 1) for x in text.splitlines() if "=" in x) if text.endswith("end\n") else {}

    def fig_job(self, f, what, wait, done):
        """Gives the plugin one job and waits for its answer."""
        n = int(time.time()) & 0xffffff
        if str(n) == self.job_out(f).get("job"):
            n += 1
        f.storbinary("STOR " + JOB + ".txt", io.BytesIO(b"job=%d\ndo=%s\nend\n" % (n, what.encode())))
        t = time.time()
        while time.time() - t < wait:
            o = self.job_out(f)
            if o.get("job") == str(n):
                if o.get("state") == "error":
                    raise Say(self.FIGTEXT.get(o.get("msg"), "Didnt work: %s. Try again" % o.get("msg")))
                if o.get("state") == done:
                    return
                if o.get("state") == "busy" and o.get("msg"):
                    self.fig_step(o["msg"], o.get("done", "0"), o.get("of", "0"))
            time.sleep(0.25)
        raise Say("The plugin isnt answering. Is the game still running?")

    def fig_step(self, msg, done, of):
        text = {"reading": "Reading the figure", "writing": "Writing, dont lift the figure", "checking": "Checking, dont lift the figure"}.get(msg)
        new = dict(self.fig, state="busy", text=text + "..." if text else "Waiting for the game to finish with it...",
                   done=int(done) if text else 0, of=int(of))
        if new != self.fig:
            self.show_fig(**new)

    def fig_try(self, fn, *a):
        """Runs one step; if it goes wrong the window says so too."""
        try:
            fn(*a)
        except Say as ex:
            self.fig_raw = None
            self.show_fig(state="error", text=str(ex))
            raise
        except (OSError, EOFError, ftplib.Error):
            self.fig_raw = None
            self.show_fig(state="error", text="Lost the PS4. Is it on with FTP running?")
            raise
        except Exception as ex:
            self.fig_raw = None
            self.show_fig(state="error", text="Didnt work: %s" % ex)
            raise

    def do_figcheck(self):
        self.fig_try(self._figcheck)

    def _figcheck(self):
        self.fig_raw = None
        self.show_fig(state="busy", text="Looking for the figure...", done=0, of=0)
        with self.ftp() as f:
            self.look_game(f)
            if not self.game:
                raise Say("The portal is still sleeping. Start the game and wait till its awake")
            if int(self.job_out(f).get("ver", 0)) < 260:
                raise Say("The plugin on your PS4 is an older one, it cant do this")
            self.fig_job(f, "read", 45, "read")
            raw = self.ps4.read(f, FIGREAD)
            if len(raw) != 1024 or raw[0] ^ raw[1] ^ raw[2] ^ raw[3] != raw[4]:
                self.fig_job(f, "release", 5, "ready")
                raise Say("Didnt read the figure right. Try again")
            tid, var, uid = raw[16] | raw[17] << 8, raw[28] | raw[29] << 8, raw[:4].hex()
            name = self.name_of(tid, var)[0]
            now, rows = figsave.info(raw), []
            for p in sorted(self.saves):
                e = self.by_ps4.get(p)
                if not e or e.get("uid") != uid:
                    continue
                d = self.ps4.read(f, p)
                if len(d) != 1024 or not figsave.same_figure(raw, d):
                    continue
                row = {"path": p, "name": "Your own copy" if e.get("own") else "Save of %s" % e["name"], "info": figsave.info(d), "problem": "", "same": False}
                try:
                    row["same"] = not figsave.plan(raw, d)
                except ValueError as ex:
                    row["problem"] = str(ex)
                row["less"] = bool(now and row["info"] and row["info"]["xp"] < now["xp"])
                rows.append(row)
            if not any(not r["same"] and not r["problem"] for r in rows):
                self.fig_job(f, "release", 5, "ready")         # nothing to write: the game can have it back at once
                text = ("%s already has this progress" % name if any(r["same"] for r in rows) else
                        "Cant save to %s: %s" % (name, rows[0]["problem"]) if rows else
                        "No save for this %s on the PS4. Use Copy my figure first and play with the copy" % name)
                return self.show_fig(state="error", text=text)
        self.fig_raw = raw
        self.show_fig(state="ready", name=name, now=now, rows=rows, text="")

    def do_figwrite(self, path):
        self.fig_try(self._figwrite, path)

    def _figwrite(self, path):
        raw, name = self.fig_raw, self.fig.get("name", "figure")
        if raw is None or path not in [r["path"] for r in self.fig.get("rows", ())]:     # only a save that was shown for this figure
            raise Say("Check the figure first")
        self.not_in_use([{"ps4": path}])
        self.show_fig(state="busy", text="Writing, dont lift the figure...", done=0, of=0)
        with self.ftp() as f:
            save = self.ps4.read(f, path)
            try:
                writes = figsave.plan(raw, save)
            except ValueError as ex:
                raise Say("Cant do that: %s" % ex)
            if not writes:
                raise Say("%s already has this progress" % name)
            dst = os.path.join(BACKUPS, "Real figures before saving")
            try:
                os.makedirs(dst, exist_ok=True)
                with open(os.path.join(dst, "%s %s %s.bin" % (time.strftime("%Y-%m-%d %H.%M.%S"), re.sub(r"[^\w .()-]", "", name), raw[:4].hex())), "wb") as o:
                    o.write(raw)
            except OSError:
                raise Say("Cant save the backup on this PC so nothing was written")
            b = b"SKYWRIT1" + raw[:4] + len(writes).to_bytes(4, "little") + b"".join(bytes([k]) + d for k, d in writes)
            f.storbinary("STOR " + JOB + ".bin", io.BytesIO(b))
            if self.ps4.read(f, JOB + ".bin") != b:
                raise Say("The PS4 didnt get the save right so nothing was written. Try again")
            self.fig_raw = None
            self.fig_job(f, "write", 90, "done")
            if self.ps4.read(f, FIGREAD) != figsave.after(raw, writes):
                raise Say("The figure doesnt look right after saving. Check it again")
        i = figsave.info(save)
        self.show_fig(state="done", text="Done! Your real %s is level %d with %d gold now" % (name, i["level"], i["gold"]))
        self.say("Saved to your real %s" % name)

    def do_figcancel(self):
        if self.fig_raw is None:
            return self.show_fig(state="none")
        self.fig_raw = None
        self.show_fig(state="none")
        with self.ftp() as f:
            self.fig_job(f, "release", 5, "ready")

    def do_backup(self):
        with self.ftp() as f:
            saves = sorted(self.ps4.list_saves(f))
            if not saves:
                raise Say("No saves to back up yet")
            dst, broken = os.path.join(BACKUPS, time.strftime("%Y-%m-%d %H.%M.%S")), []
            for p in saves:
                data = self.ps4.read(f, p)
                if len(data) != 1024:
                    broken.append(os.path.basename(p))
                try:
                    os.makedirs(dst, exist_ok=True)
                    with open(os.path.join(dst, os.path.basename(p)), "wb") as o:
                        o.write(data)
                except OSError:
                    raise Say("Cant save the backup on this PC. Is the disk full?")
        text = "Backed up %d save%s to this PC" % (len(saves), "" if len(saves) == 1 else "s")
        self.say(text + (". These look broken: " + ", ".join(broken[:3]) if broken else ""), "warn" if broken else "ok")

    # ---------- what the window shows ----------
    def catalog(self):
        return {"groups": GROUPS, "games": sorted({e["game"] for e in self.list}),
                "list": [{"key": e["key"], "name": e["name"], "game": e["game"], "sub": short_kind(e), "group": e["group"],
                          "swap": "top" in e} for e in self.list],
                "chests": [e["name"] for e in self.chests], "chest": 0, "empty": not self.list}

    def keys_on(self, k):
        return [v["entry"].get("ps4") for v in (self.slots[k], self.slots[k + BOTTOM]) if v]

    def player(self, k):
        top, bottom = self.slots[k], self.slots[k + BOTTOM]
        on = [v for v in (top, bottom) if v]
        if not on:
            return None
        tests = [v for v in on if v["test"]]
        note = "Saves by itself" if not tests else "Test, not saved" if len(tests) == len(on) else \
            "Only the %s half saves" % ("bottom" if top["test"] else "top")
        out = {"note": note, "test": bool(tests), "name": on[0]["entry"]["name"] if on[0]["test"] else self.called(on[0]["entry"])}
        if bottom or "half" in top["entry"]:
            def nm(v):
                return v["entry"].get("swapper", v["entry"]["name"]) if v else None
            out["top"], out["bottom"] = nm(top), nm(bottom)
            if out["top"] == out["bottom"]:
                out["name"] = out["top"]
            else:
                out["name"] = None
        return out

    def state(self):
        saved, on, info, names = {}, {}, {}, {}
        for e in self.list + self.own:
            n = sum(x["ps4"] in self.saves for x in parts(e))
            if n:
                saved[e["key"]] = "yes" if n == len(parts(e)) else "half"
                i = next((self.infos[x["ps4"]] for x in parts(e) if self.infos.get(x["ps4"])), None)   # a Swapper: its top half
                if i:
                    info[e["key"]] = [i["level"], i["gold"]]
                    if i.get("name"):
                        names[e["key"]] = i["name"]
            for k in (1, 2):
                if any(v and v["entry"] in parts(e) for v in (self.slots[k], self.slots[k + BOTTOM])):
                    on.setdefault(e["key"], []).append(k)
        c = self.slots[CHEST]
        return {"link": self.link.state(), "rev": self.rev, "online": self.online, "game": self.game, "busy": self.busy > 0, "msg": self.msg, "saved": saved, "on": on, "info": info, "names": names,
                "players": {"1": self.player(1), "2": self.player(2)},
                "chest_on": next((i for i, e in enumerate(self.chests) if c and e is c["entry"]), None),
                "own": [{"key": e["key"], "name": e["name"], "game": e["game"], "sub": "Your own figure", "group": e["group"],
                         "swap": "top" in e, "own": True} for e in self.own],
                "fig": self.fig, "real_on": self.real_on, "real_seen": self.real_seen,
                "real": [{"path": r["path"], "name": r["name"], "here": r["here"], "problem": r["problem"], "chest": r["chest"],
                          "copied": r["path"] in self.saves} for r in self.real]}

    def command(self, name, a):
        """Called by the window. Every command runs as a job, in the order it was clicked."""
        if self.link.command(name, a):
            return
        if name == "put":
            self.job(self.do_put, 2 if a.get("player") == 2 else 1, str(a.get("key")), a.get("half") if a.get("half") in ("top", "bottom") else None)
        elif name == "none" and a.get("player") in (1, 2, 3):
            self.job(self.do_none, a["player"])
        elif name == "chest":
            self.job(self.do_chest, int(a.get("i", 0)))
        elif name in ("create", "remove"):
            self.job(self.do_create if name == "create" else self.do_remove, str(a.get("key")))
        elif name == "copy":
            self.job(self.do_copy, str(a.get("path")))
        elif name == "figcheck":
            if not self.busy:
                self.job(self.do_figcheck)
        elif name == "figwrite":
            self.job(self.do_figwrite, str(a.get("path")))
        elif name == "figcancel":
            self.job(self.do_figcancel)
        elif name in ("load", "real", "backup"):
            if name != "backup" and self.busy:
                return                          # these repeat by themselves; never pile them up
            self.job({"load": self.do_load, "real": self.do_real, "backup": self.do_backup}[name])
        elif name == "folder":
            os.makedirs(BACKUPS, exist_ok=True)
            os.startfile(BACKUPS)
        elif name == "figures":
            os.makedirs(FIGURES, exist_ok=True)
            os.startfile(self.folder if os.path.isdir(self.folder) else FIGURES)


# ---------------------------------------------------------------- start
def main(argv):
    got = link.start(argv, Core, "skyportal", UI, lambda core: {"catalog": core.catalog()}, PORT, "1320,860")
    if not got:
        return
    core, srv, window = got
    if core.link.on:
        core.job(core.do_load)
    tried = looked = time.time()
    while not link.closed(srv, window) or (core.busy and time.time() - srv.last_seen < 300):      # finish what was started, but never hang around
        time.sleep(1)
        now = time.time()
        if core.online and not core.busy and srv.windows and now - looked > 4 and core.jobs.empty():
            looked = now
            core.look()
        if core.online is False and core.link.on and not core.busy and srv.windows and now - tried > 15:
            tried = now                   # the PS4 was off: look again now and then
            try:
                socket.create_connection((core.link.host, core.link.port), timeout=2).close()
                core.job(core.do_load)
            except OSError:
                pass


if __name__ == "__main__":
    link.run(main, sys.argv[1:])
