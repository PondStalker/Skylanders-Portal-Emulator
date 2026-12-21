"""Shared by the three apps: where the PS4 is (IP + port, auto connect, find it in the home network) and the small web server behind the window.

Safety rules, all in this one file:
- the window's server only listens on this PC (127.0.0.1), answers only its own window (Host, Origin and Sec-Fetch-Site are checked) and
  every command needs the secret code that is made fresh at each start
- the page may only load its own files (Content-Security-Policy) and can't be shown inside another page
- the page itself (it holds that code) only opens with the key this app put in its window's address
- the PS4 has to be in your own network; the app checks that it really is a PS4 with GoldHEN before it writes anything
- whatever comes back from the PS4 has a size limit and a time limit
"""
import concurrent.futures
import configparser
import ftplib
import hmac
import http.client
import http.server
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import types
import webbrowser

HOME = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
NEAR = HOME + [ipaddress.ip_network(n) for n in ("169.254.0.0/16", "127.0.0.0/8")]      # a cable straight to the PS4, this PC
UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
MOST = 256 * 1024                     # normal files here are a few KB at most
FROZEN = getattr(sys, "frozen", False)                       # running as the .exe
MINE = os.path.dirname(sys.executable) if FROZEN else None   # the folder the .exe is in
try:
    from pages import FILES                                  # the .exe has the page, the looks and the lists inside it: {name: bytes}
except ImportError:
    FILES = {}


def part(folder, name):
    """A file that belongs to the app itself (None = there is none): out of the .exe, or from the folder of the code."""
    if FILES:
        return FILES.get(name)
    try:
        with open(os.path.join(folder, name), "rb") as f:
            return f.read()
    except OSError:
        return None


def store(here):
    """Where the app keeps what it writes itself. The .exe: "data" next to it, for the settings, the window's data (like a browser profile)
    and temp files, so nothing ends up anywhere else on the PC. Only if Windows doesn't let it write there (like in Program Files) it takes
    the user's AppData folder."""
    if not MINE:
        return here
    for d in (os.path.join(MINE, "data"), os.path.join(os.environ.get("LOCALAPPDATA") or MINE, "PondStalker", os.path.basename(MINE))):
        try:
            t = os.path.join(d, "temp")
            os.makedirs(t, exist_ok=True)
            p = os.path.join(t, "test")
            with open(p, "w"):
                pass
            os.remove(p)
        except OSError:
            continue
        os.environ["TEMP"] = os.environ["TMP"] = t       # only for this app and its window
        break
    return d
TITLES = {"skyportal": "Skylanders Portal", "legopad": "LEGO Toy Pad", "infpad": "Infinity Base"}
SHOWN = {"ready": threading.Event()}                         # the .exe's own window: set up by start(), shown by run()


class Say(Exception):
    """A normal 'can't do that' message for the window."""


# ---------------------------------------------------------------- the PS4's address
def check(host, port):
    """(ip, port) if it can be a PS4 at home, else Say."""
    try:
        ip = ipaddress.IPv4Address(str(host or "").strip())
    except ValueError:
        raise Say("Thats not an IP address, it should look like 192.168.1.50") from None
    if not any(ip in n for n in NEAR):
        raise Say("That IP isnt on your own network")
    text = str(port or "").strip()
    if not re.fullmatch(r"[0-9]{1,5}", text) or not 1 <= int(text) <= 65535:
        raise Say("Thats not a port, GoldHEN uses 2121")
    return str(ip), int(text)


class Ftp(ftplib.FTP):
    """Python's FTP, but nothing on the other side can keep it busy forever or fill the memory, and data only ever comes from the same address."""
    SLOW = 25                         # seconds for one line or one list
    buf, until = b"", float("inf")    # until = when the whole visit has to be over

    def end(self, secs=0):
        return min(time.monotonic() + (secs or self.SLOW), self.until)

    def getline(self):
        end = self.end()
        while b"\n" not in self.buf:
            if len(self.buf) > 8192 or time.monotonic() > end:
                raise ftplib.Error("odd answer")
            d = self.sock.recv(4096)
            if not d:
                raise EOFError
            self.buf += d
        line, _, self.buf = self.buf.partition(b"\n")
        return line.decode("utf-8", "replace").rstrip("\r")

    def getmultiline(self):
        line = out = self.getline()
        if line[3:4] == "-":
            for _ in range(200):
                line = self.getline()
                out += "\n" + line
                if line[:3] == out[:3] and line[3:4] != "-":
                    return out
            raise ftplib.Error("odd answer")
        return out

    def makepasv(self):
        return self.host, super().makepasv()[1]

    def nlst(self, path):
        raw, end = b"", self.end()
        self.sendcmd("TYPE A")
        with self.transfercmd("NLST " + path) as c:
            while True:
                d = c.recv(8192)
                if not d:
                    break
                raw += d
                if len(raw) > MOST or time.monotonic() > end:
                    raise ftplib.Error("%s is too big" % path)
        self.voidresp()
        return [n for n in raw.decode("utf-8", "replace").replace("\r", "").split("\n") if n]


def open_ftp(host, port, timeout=6, total=None):
    f = Ftp()
    if total:
        f.until = time.monotonic() + total
    f.connect(host, port, timeout=timeout)
    f.login()
    return f


def read(f, path, most=MOST, rest=None):
    """A file from the PS4, never more than `most` bytes and never longer than a minute."""
    b, end = io.BytesIO(), f.end(60)

    def take(d):
        if b.tell() + len(d) > most or time.monotonic() > end:
            raise ftplib.Error("%s is too big" % path)
        b.write(d)
    if rest is None:
        f.retrbinary("RETR " + path, take)
    else:
        f.retrbinary("RETR " + path, take, rest=rest or None)
    return b.getvalue()


def names(f, path):
    """Names (without folders) in a folder on the PS4."""
    try:
        return [re.split(r"[/\\]", n.rstrip("/\\"))[-1] for n in f.nlst(path)]
    except ftplib.error_perm:
        return []


def is_ps4(f):
    return "GoldHEN" in names(f, "/data")


def my_nets():
    """The home networks this PC is in, as '192.168.1.'; the one it really uses first."""
    out = []
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.254.254.254", 9))             # (UDP: nothing is sent, Windows only picks the way out)
        out.append(s.getsockname()[0])
    except OSError:
        pass
    finally:
        s.close()
    try:
        out += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    nets = []
    for a in out:
        n = a.rpartition(".")[0] + "."
        if n not in nets and any(ipaddress.ip_address(a) in h for h in HOME):
            nets.append(n)
    return nets[:2]                                  # the way out first, at most one more (no sweep of VPN or virtual networks)


def find_ps4(port, nets=None):
    """Every PS4 with GoldHEN's FTP on in the home network. Only when "Find my PS4" is clicked, only the FTP port,
    32 at a time so it doesnt look like a flood to security programs. Takes a few seconds."""
    def ask(ip):
        try:
            socket.create_connection((ip, port), 0.8).close()
            f = open_ftp(ip, port, 4, 10)
        except Exception:                     # whatever lives there: not a PS4
            return None
        try:
            return ip if is_ps4(f) else None
        except Exception:
            return None
        finally:
            f.close()
    with concurrent.futures.ThreadPoolExecutor(32) as ex:
        for n in my_nets() if nets is None else nets:
            hits = [x for x in ex.map(ask, [n + str(i) for i in range(1, 255)]) if x]
            if hits:
                return hits
    return []


class Link:
    """The connect screen: address, auto connect, and how it is going. Kept in settings.ini next to the app."""

    def __init__(self, ini, changed):
        self.ini, self.changed = ini, changed
        self.writing = threading.Lock()               # two commands at once: one saves after the other
        self.cfg = configparser.ConfigParser(interpolation=None)
        try:
            self.cfg.read(ini, encoding="utf-8")
        except (configparser.Error, UnicodeDecodeError):
            self.cfg = configparser.ConfigParser(interpolation=None)
        self.host, self.port = "", 2121
        self.auto = self.cfg.get("ps4", "auto connect", fallback="yes") != "no"
        try:
            self.host, self.port = check(self.cfg.get("ps4", "ip", fallback=""), self.cfg.get("ps4", "port", fallback="2121"))
        except Say:
            pass
        try:
            self.themes = json.loads(part(os.path.dirname(UI), "ui/themes.json") or b"[]")        # the looks: [{id, name}], the first one is the normal one
        except ValueError:
            self.themes = []
        self.theme, self.light = "", False
        self.wear(self.cfg.get("look", "theme", fallback="")) or self.wear(self.themes[0]["id"] if self.themes else "")
        self.light = self.cfg.get("look", "light", fallback="no") == "yes"      # light mode was picked: all white until another look is picked
        self.on = bool(self.host) and self.auto       # may the app connect (again) by itself right now?
        self.busy = self.finding = False
        self.found, self.text, self.kind = [], "", ""
        self.go = lambda: None                        # set by the app: connect to the new address

    def wear(self, theme):
        """Another look; only one from the list counts."""
        ok = theme in [t["id"] for t in self.themes]
        if ok:
            self.theme, self.light = theme, False
        return ok

    def save(self):
        with self.writing:
            for s in ("ps4", "look"):
                if not self.cfg.has_section(s):
                    self.cfg.add_section(s)
            self.cfg["look"].update({"theme": self.theme, "light": "yes" if self.light else "no"})
            self.cfg["ps4"].update({"ip": self.host, "port": str(self.port), "auto connect": "yes" if self.auto else "no"})
            try:
                with open(self.ini + ".tmp", "w", encoding="utf-8") as f:
                    self.cfg.write(f)
                os.replace(self.ini + ".tmp", self.ini)
            except OSError as ex:
                print("settings:", repr(ex))

    def tell(self, text, kind=""):
        self.text, self.kind = text, kind
        self.changed()

    def connect(self, host, port):
        self.host, self.port = check(host, port)
        self.on = self.busy = True
        self.save()
        self.tell("Connecting...")
        self.go()

    def command(self, name, a):
        """The buttons of the connect screen and the theme menu. False = not one of mine."""
        if name == "theme":
            if self.wear(a.get("id")):
                self.save()
        elif name == "light":
            self.light = True
            self.save()
        elif name == "auto":
            self.auto = a.get("auto") is True
            self.save()
            self.changed()
        elif name == "connect":
            self.auto, self.found = a.get("auto") is True, []
            try:
                self.connect(a.get("host"), a.get("port"))
            except Say as ex:
                self.tell(str(ex), "warn")
        elif name == "find":
            if not self.finding and not self.busy:
                try:
                    port = check("192.168.1.1", a.get("port"))[1]
                except Say as ex:
                    self.tell(str(ex), "warn")
                    return True
                self.auto, self.finding, self.found = a.get("auto") is True, True, []
                self.tell("Looking for your PS4...")
                threading.Thread(target=self.look_around, args=(port,), daemon=True).start()
        else:
            return False
        return True

    def look_around(self, port):
        hits = []
        try:
            hits = find_ps4(port)
        finally:
            self.finding = False
        if len(hits) == 1:
            self.connect(hits[0], port)
        elif hits:
            self.found, self.port = hits, port
            self.tell("Found %d, which one?" % len(hits))
        else:
            self.tell("Cant find a PS4. Make sure its on with FTP running and on the same network as this PC", "warn")

    def up(self):
        """The app reached the PS4."""
        if self.busy or self.text:
            self.busy = False
            self.tell("")

    def down(self, why=""):
        """The app couldn't reach it (or lost it). Without auto connect it waits for a click now."""
        was = self.busy, self.on, self.text
        self.busy = False
        self.on = self.on and self.auto
        self.text, self.kind = why or "Cant reach %s. Is the PS4 on with FTP running?" % self.host, "warn"
        if was != (self.busy, self.on, self.text):
            self.changed()

    def state(self):
        return {"host": self.host, "port": self.port, "auto": self.auto, "on": self.on, "busy": self.busy, "finding": self.finding,
                "found": self.found, "text": self.text, "kind": self.kind}


# ---------------------------------------------------------------- the window (local web page)
class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):              # no other program may sit down on the same number
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, core, name, ui, boot, port):
        super().__init__(("127.0.0.1", port), Handler)
        self.core, self.name, self.ui, self.boot = core, name, ui, boot        # boot() = what the page gets to start with
        self.token, self.key = secrets.token_urlsafe(24), secrets.token_urlsafe(24)      # for the commands / for the page
        self.show, self.shown = None, 0            # show() = one more window
        self.windows, self.last_seen, self.bye = 0, time.time(), False
        self.lock = threading.Lock()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "window", ""
    timeout = 30                      # a caller that says nothing doesn't keep us waiting
    TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml",
             ".css": "text/css; charset=utf-8"}

    def log_message(self, *_):
        pass

    def head(self, code, ctype, more=()):
        self.send_response(code)
        for k, v in (("Content-Type", ctype), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                     ("Referrer-Policy", "no-referrer"), ("Cross-Origin-Resource-Policy", "same-origin"), ("Cross-Origin-Opener-Policy", "same-origin"), *more):
            self.send_header(k, v)

    def answer(self, code, body=b"", ctype="application/json", more=()):
        self.head(code, ctype, more)
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def refuse(self, code):
        self.close_connection = True      # what is left of the request isn't read any more
        self.answer(code)

    def local(self):
        """Only this PC's own window may talk to us: no other web site, no other name for this address."""
        h = self.headers
        mine = ["%s:%d" % (n, self.server.server_port) for n in ("127.0.0.1", "localhost")]
        return (h.get("Host", "") in mine and h.get("Origin", "http://" + h["Host"]) == "http://" + h["Host"] and
                h.get("Sec-Fetch-Site", "none") in ("none", "same-origin"))

    def right(self, text, secret=None):
        return isinstance(text, str) and hmac.compare_digest(text.encode("utf-8", "replace"), (secret or self.server.token).encode())

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if not self.local():
            return self.refuse(403)
        if path == "/hello":
            return self.answer(200, json.dumps(self.server.name).encode())
        if path == "/events":
            return self.events() if query[:2] == "t=" and self.right(query[2:]) else self.refuse(403)
        theme, light = self.server.core.link.theme, self.server.core.link.light
        name = {"/": "index.html", "/theme.css": theme + ".css", "/icon.svg": theme + ".svg"}.get(path, path[1:])      # the look in use
        body = part(os.path.dirname(self.server.ui), "ui/" + name) if re.fullmatch(r"[a-z\-]+\.(html|svg|js|css)", name) else None
        if body is None:
            return self.answer(404)
        more = ()
        if name == "index.html":
            if query[:2] != "k=" or not self.right(query[2:], self.server.key):
                return self.refuse(403)       # the page with the secret code: only for the window this app opened
            nonce = secrets.token_urlsafe(16)
            boot = json.dumps({"token": self.server.token, "theme": theme, "light": light, "themes": self.server.core.link.themes, **self.server.boot()}).replace("<", "\\u003c")
            if light:
                body = body.replace(b'class="dark"', b'class="dark light"', 1)
            body = body.replace(b"__NONCE__", nonce.encode()).replace(b"/*BOOT*/null", boot.encode())
            more = (("Content-Security-Policy", "default-src 'none'; script-src 'self' 'nonce-%s'; style-src 'self' 'nonce-%s'; img-src 'self'; "
                     "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" % (nonce, nonce)),)
        self.answer(200, body, self.TYPES[os.path.splitext(name)[1]], more)

    def do_POST(self):
        if not self.local() or "Transfer-Encoding" in self.headers:
            return self.refuse(403)
        if self.path == "/show":              # the app was started a second time: the first one opens a window
            with self.server.lock:
                ok = self.server.show and time.time() - self.server.shown > 2
                if ok:
                    self.server.shown = time.time()
            if ok:
                self.server.show()
            return self.refuse(200)
        if not self.path.startswith("/api/"):
            return self.refuse(403)
        size = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,5}", size) or int(size) > 10000:
            return self.refuse(413)
        try:
            a = json.loads(self.rfile.read(int(size)) or b"{}")
        except (ValueError, RecursionError):
            return self.refuse(400)
        if not isinstance(a, dict) or not self.right(a.get("token")):
            return self.refuse(403)
        name = self.path[5:]
        if name == "bye":
            self.server.bye, self.server.last_seen = True, time.time()
        else:
            try:
                self.server.core.command(name, a)
            except (TypeError, ValueError, OverflowError):
                return self.answer(400)
        self.answer(200, b"true")

    def events(self):
        core, srv = self.server.core, self.server
        self.close_connection = True
        self.head(200, "text/event-stream", (("Connection", "close"),))
        self.end_headers()
        with srv.lock:
            srv.windows += 1
            srv.bye = False
        rev = -1
        try:
            while True:
                with core.cond:
                    if core.rev == rev:
                        core.cond.wait(2)
                    new, rev = core.rev != rev, core.rev
                self.wfile.write(("data: %s\n\n" % json.dumps(core.state()) if new else ": still here\n\n").encode())
                self.wfile.flush()
        except OSError:
            pass
        finally:
            with srv.lock:
                srv.windows -= 1
                srv.last_seen = time.time()


def window_kit():
    """Gets pywebview (the window) ready for the .exe, which only has the pieces it really needs."""
    try:
        import ssl  # noqa: F401
    except ImportError:                   # left out: nothing here uses https, pywebview only wants the name to be there
        sys.modules["ssl"] = types.ModuleType("ssl")
    import webview
    from webview import util
    webview.settings["ALLOW_FILE_URLS"] = False   # no file:// pages that can read other files on this PC
    scripts = {n: b.decode("utf-8") for n, b in FILES.items() if n.startswith("webview/")}
    if scripts:                           # its scripts are inside the .exe, its .dll files are together in one folder
        lib = os.path.join(os.path.dirname(util.__file__), "lib")
        util.get_js_dir, util.glob, util.open = (lambda: ""), (lambda *_, **__: list(scripts)), (lambda n: io.StringIO(scripts[n]))
        util.interop_dll_path = lambda n: lib if n.startswith("win-") else os.path.join(lib, n)
    return webview


def own_window(url, size, title):
    """The .exe's own window (Edge's engine inside, no tabs, no address bar)."""
    import webview
    w, h = (int(x) for x in size.split(","))
    webview.create_window(title, url, width=w, height=h, background_color="#101014")


def run(main, argv):
    """Starts the app. The .exe's own window has to run on the first thread, so there the app itself runs beside it."""
    if sys.stdout is None:                # pythonw and the .exe have no console
        sys.stdout = sys.stderr = open(os.devnull, "w")
    if not FROZEN:
        return main(argv)
    data = store(MINE)
    webview = window_kit()
    done = threading.Event()

    def app():
        try:
            main(argv)
        finally:
            done.set()
            SHOWN["ready"].set()
            for w in list(webview.windows):   # the app stopped (light mode): its window goes too
                try:
                    w.destroy()
                except Exception:
                    pass
    threading.Thread(target=app, daemon=True).start()
    SHOWN["ready"].wait()
    if not done.is_set() and webview.windows:
        srv = SHOWN["srv"]
        try:
            webview.start(gui="edgechromium", private_mode=False, storage_path=data)
        except Exception:                 # no Edge engine on this PC: a browser window instead
            srv.show = lambda: open_window(SHOWN["url"], SHOWN["size"])
            srv.show()
            done.wait()
            return
        srv.bye, srv.last_seen = True, time.time()   # its window was closed
    done.wait()


def open_window(url, size):
    """An app window (no tabs, no address bar): Chrome if it is there, else Edge, else the normal browser."""
    for exe in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"):
        for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""), os.environ.get("LOCALAPPDATA", "")):
            p = os.path.join(base, exe)
            if base and os.path.isfile(p):
                subprocess.Popen([p, "--app=" + url, "--window-size=" + size, "--no-first-run", "--no-default-browser-check"])
                return
    webbrowser.open(url)


def already_running(port, name, show):
    """Is this app open already? show: then it shall open a window."""
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        c.request("GET", "/hello")
        if c.getresponse().read(200) != json.dumps(name).encode():
            return False
        if show:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("POST", "/show")
            c.getresponse()
        return True
    except (OSError, http.client.HTTPException):
        return False


def start(argv, make_core, name, ui, boot, port, size):
    """Opens the window. (core, server, with window?) or None when the app was open already."""
    if "--port" in argv:
        port = int(argv[argv.index("--port") + 1])
    window = "--no-window" not in argv
    if already_running(port, name, window):
        SHOWN["ready"].set()
        return None
    core = make_core()
    try:
        srv = Server(core, name, ui, lambda: boot(core), port)
    except OSError:                       # another program uses that number
        srv = Server(core, name, ui, lambda: boot(core), 0)
    url = "http://127.0.0.1:%d/?k=%s" % (srv.server_port, srv.key)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if window and FROZEN:
        SHOWN.update(srv=srv, url=url, size=size, name=name)
        srv.show = lambda: own_window(url, size, TITLES.get(name, name))
        srv.show()
    elif window:
        srv.show = lambda: open_window(url, size)
        srv.show()
    else:
        print(url, flush=True)
    SHOWN["ready"].set()
    return core, srv, window


def closed(srv, window):
    """Window closed (or the PC slept for half an hour): time to stop."""
    return srv.windows == 0 and window and time.time() - srv.last_seen > (5 if srv.bye else 1800)
