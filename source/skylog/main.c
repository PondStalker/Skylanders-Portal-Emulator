// skylog 2.82: GoldHEN plugin for Skylanders Imaginators on the PS4 (CUSA05158 01.00 only, checked first). By PondStalker.
// Puts virtual figures (P1/P2, Swapper halves, a chest; picked in the PC app) on the Portal of Power. With a real portal plugged in they
// are added to it; without one the game gets a pretend portal. It can also copy real figures and write progress back to them.
// NOTHING is touched at load: a worker thread waits until the game's own portal code runs, then takes over the game's calls to libSceUsbd.
// Nothing is written to files of the game. Everything is in /data/skylog (log.txt = what happened, a new one every start).

#include <Common.h>
#include <HDE64.h>
#include <orbis/Usbd.h>

typedef int32_t s32;
typedef int64_t s64;

#define attr_module_hidden __attribute__((weak)) __attribute__((visibility("hidden")))
#define attr_public __attribute__((visibility("default")))

attr_public const char *g_pluginName = "skylog";
attr_public const char *g_pluginDesc = "Virtual figures and a pretend portal for Skylanders Imaginators";
attr_public const char *g_pluginAuth = "PondStalker";
attr_public uint32_t g_pluginVersion = 0x00000282;

// ---------- log file ----------
static int g_fd = -1;
static volatile char g_lock;
static uint64_t g_t0;

static void lk(void) { while (__atomic_test_and_set(&g_lock, __ATOMIC_ACQUIRE)) { } }
static void ulk(void) { __atomic_clear(&g_lock, __ATOMIC_RELEASE); }

static void logw(const char *fmt, ...) {
    char line[700];
    uint64_t us = sceKernelGetProcessTime() - g_t0;
    int n = snprintf(line, sizeof line, "%6lu.%03lu ", (unsigned long)(us / 1000000), (unsigned long)((us / 1000) % 1000));
    va_list ap;
    va_start(ap, fmt);
    n += vsnprintf(line + n, sizeof line - n, fmt, ap);
    va_end(ap);
    if (n > (int)sizeof line - 2) n = sizeof line - 2;
    line[n++] = '\n';
    lk();
    if (g_fd >= 0) sceKernelWrite(g_fd, line, n);
    ulk();
}

static void hexs(char *out, const uint8_t *p, int len) {
    static const char H[] = "0123456789abcdef";
    int o = 0;
    for (int i = 0; i < len; i++) { out[o++] = H[p[i] >> 4]; out[o++] = H[p[i] & 15]; out[o++] = ' '; }
    out[o] = 0;
}

static void notify(const char *text) {
    OrbisNotificationRequest r;
    memset(&r, 0, sizeof r);
    r.type = NotificationRequest;
    r.useIconImageUri = 1;
    r.targetId = -1;
    strncpy(r.message, text, sizeof r.message - 1);
    strcpy(r.iconUri, "cxml://psnotification/tex_icon_system");
    sceKernelSendNotificationRequest(0, &r, sizeof r, 0);
}

static int readable(uint64_t a, int len) {
    void *s = 0, *e = 0;
    int32_t p = 0;
    if (!a || sceKernelQueryMemoryProtection((void *)a, &s, &e, &p) != 0) return 0;
    if (!(p & 1)) return 0;
    return (uint64_t)e >= a + len;
}

//TEST-BEGIN
#ifndef GAPI
#define GAPI   // calling convention of the game (the PC tests set it)
#endif
// ---------- originals (Detour stubs), filled in before a hook can run ----------
typedef GAPI int32_t (*fn_list)(libusb_device ***);
typedef GAPI int32_t (*fn_desc)(libusb_device *, struct libusb_device_descriptor *);
typedef GAPI int32_t (*fn_open)(libusb_device *, libusb_device_handle **);
typedef GAPI int32_t (*fn_hi)(libusb_device_handle *, int32_t);
typedef GAPI int32_t (*fn_h)(libusb_device_handle *);
typedef GAPI int32_t (*fn_ctrl)(libusb_device_handle *, uint8_t, uint8_t, uint16_t, uint16_t, unsigned char *, uint16_t, uint32_t);
typedef GAPI void (*fn_fill)(struct libusb_transfer *, libusb_device_handle *, unsigned char, unsigned char *, int32_t,
                        libusb_transfer_cb_fn, void *, uint32_t);
typedef GAPI int32_t (*fn_submit)(struct libusb_transfer *);

enum { I_LIST, I_DESC, I_OPEN, I_CLAIM, I_KACT, I_KDET, I_CONN, I_CTRL, I_FILL, I_SUBMIT, NHOOKS };
static void *volatile g_orig[NHOOKS];
static void *wait_orig(int i) { void *p; while (!(p = g_orig[i])) { } return p; }   // tiny window during hooking
#define ORIG(i, T) ((T)wait_orig(i))

// ---------- virtual figures (2.40) ----------
// Virtual figures on the real portal. The PC app writes /data/skylog/portal.txt:
//   p1=<save file on the PS4>|<name>   (or p1=none)   player 1: a character, or a Swapper's top half
//   p2=...                                            player 2, same
//   p3=...                                            item (one chest; the game refuses more than one)
//   p4=... p5=...                                     player 1 / player 2: a Swapper's bottom half
//   last line "end"
// Each figure is played from, and saved back to, its own save file (via <file>.tmp + rename) within a second of a write.
// Reads ('Q') and writes ('W') for a virtual figure never reach the real portal: we answer them; the answer goes to the game
// in place of one status report, and our "figure present" bits are added to every status report.
#define NV 5
#define ITEM 2
#define BOTTOM 3   // slot of a player's bottom half = player slot + 3
static const char *SL[NV] = {"P1", "P2", "Item", "P1 bottom", "P2 bottom"};
// The game numbers players by portal index, lowest = player 1 (2.10: P1 at 7 + P2 at 6 came out swapped). Order on the portal:
// item (3 and below), P1, P1 bottom, P2, P2 bottom (4, 5, 6, 7).
static const int RANK[NV] = {0, 2, -1, 1, 3};
// time a figure stays "being taken off" before its spot is reused
#define OFFWAIT(k) ((k) == ITEM ? 300000ULL : 1000000ULL)
typedef struct {
    volatile int state;        // 0 off, 1 on the portal, 2 being taken off
    volatile int added;        // status reports left that say "just added" (3)
    volatile int removing;     // status reports left that say "just removed" (2)
    volatile int dirty;
    int idx;                   // portal index (fig byte = 0x10 | idx)
    volatile int used;         // the game wrote to it since it was put on = it belongs to a player now
    uint64_t off_at;           // when it was taken off (us)
    uint8_t img[1024];
    char path[200], name[64];
} VFig;
static VFig g_v[NV];
static volatile uint64_t g_taken[16];   // when a real figure took this index away from a virtual one
static volatile uint32_t g_realst;   // last real status bits (before ours)
static volatile char g_vlock;
static void vl(void) { while (__atomic_test_and_set(&g_vlock, __ATOMIC_ACQUIRE)) { } }
static void vu(void) { __atomic_clear(&g_vlock, __ATOMIC_RELEASE); }
static uint8_t g_q[8][32];
static int g_qh, g_qt;
static void vqueue(const uint8_t *r) {
    vl();
    int n = (g_qt + 1) & 7;
    if (n != g_qh) { memcpy(g_q[g_qt], r, 32); g_qt = n; }
    vu();
}
static int vpop(uint8_t *r) {
    int got = 0;
    vl();
    if (g_qh != g_qt) { memcpy(r, g_q[g_qh], 32); g_qh = (g_qh + 1) & 7; got = 1; }
    vu();
    return got;
}
static VFig *vfind(uint8_t fig) {
    for (int i = 0; i < NV; i++) if (g_v[i].state && (0x10 | g_v[i].idx) == fig) return &g_v[i];
    return 0;
}

// ---------- real figures ----------
// Remembers what the game itself reads from real figures on the portal (it also reads back what it writes). Nothing extra is
// sent to the portal or the figure. The worker puts it in /data/skylog/real.bin for the PC app:
//   "SKYREAL1", then per figure: index, on the portal now (0/1), 6 x 0, 8 bytes "blocks seen" bitmap, 1024 bytes data
typedef struct { uint8_t img[1024], seen[8]; volatile int present; volatile uint64_t last; } RFig;
static RFig g_r[16];
static volatile int g_rdirty;
static void real_status(uint32_t st) {
    for (int i = 0; i < 16; i++) {
        int p = (st >> (2 * i)) & 1;   // 1 = there, 3 = just put on
        if (p == g_r[i].present) continue;
        vl();
        if (p) { memset(g_r[i].seen, 0, 8); memset(g_r[i].img, 0, 1024); }   // another figure: start over
        g_r[i].present = p;
        vu();
        g_rdirty = 1;
    }
}
static void real_reply(const uint8_t *b, uint64_t now) {   // "Q", 0x10 | index, block, 16 bytes
    if ((b[1] & 0xf0) != 0x10 || b[2] > 63 || vfind(b[1])) return;
    RFig *f = &g_r[b[1] & 15];
    vl();
    memcpy(f->img + b[2] * 16, b + 3, 16);
    f->seen[b[2] >> 3] |= 1 << (b[2] & 7);
    f->last = now;
    vu();
    g_rdirty = 1;
}
static void real_step(uint64_t now) {
    static uint8_t out[8 + 16 * 1040];
    if (!g_rdirty) return;
    for (int i = 0; i < 16; i++) if (g_r[i].present && now - g_r[i].last < 1500000) return;   // the game is still busy with one
    g_rdirty = 0;
    int n = 8;
    memcpy(out, "SKYREAL1", 8);
    vl();
    for (int i = 0; i < 16; i++) {
        int any = 0;
        for (int j = 0; j < 8; j++) any |= g_r[i].seen[j];
        if (!any) continue;
        memset(out + n, 0, 8);
        out[n] = i; out[n + 1] = g_r[i].present;
        memcpy(out + n + 8, g_r[i].seen, 8);
        memcpy(out + n + 16, g_r[i].img, 1024);
        n += 1040;
    }
    vu();
    int fd = sceKernelOpen("/data/skylog/real.tmp", 0x0001 | 0x0200 | 0x0400, 0777), w = -1;
    if (fd >= 0) { w = (int)sceKernelWrite(fd, out, n); sceKernelClose(fd); }
    int rn = w == n ? sceKernelRename("/data/skylog/real.tmp", "/data/skylog/real.bin") : -1;
    logw("real figures: %d in real.bin (write %d, rename %d)", (n - 8) / 1040, w, rn);
}

// ---------- save to figure ----------
// Lets the PC app read and write the real figure on the real portal. The game must not see it half written, so the figure is
// hidden from the game first (as if it was lifted), then read or written here, then shown again: the game reads it fresh.
// Commands go out on the game's own portal thread, right where the game asks "still connected?" (every round, under its own lock,
// outside of any callback); the answers are caught in my_cb and never reach the game.
//   app -> /data/skylog/job.txt   job=<number> / do=read|write|release / end      (job.bin goes first for a write)
//   app -> /data/skylog/job.bin   "SKYWRIT1", 4 bytes serial, 4 bytes count, then count x (block, 16 bytes), written in that order
//   us  -> /data/skylog/job.out   job= / state=starting|ready|busy|read|done|error / done= / of= / msg= / end
//   us  -> /data/skylog/figread.bin   all 64 blocks as read from the figure (before "read" and again, after writing, before "done")
// Never written, whatever the app asks: blocks 0 and 1 (who it is) and the key blocks. Every block is read back after writing.
enum { J_NONE, J_QUIET, J_HIDE, J_READ, J_GOT, J_HELD, J_WHO, J_WRITE, J_CHECK, J_DONE };   // J_GOT = all read, J_HELD = the app decides, J_WHO = still the same figure?
static struct {
    volatile int st, hide, wait, fail, lost;
    int id, idx, out, in;              // out/in = status reports left that say "just removed" / "just added"
    int pos, verify, tries, wn, other;
    uint64_t since;
    volatile uint64_t sent, act;
    uint8_t img[1024], blk[64], dat[64][16];
} J;
static int g_mode;                     // 0 = not ready yet, 1 = real portal, 2 = pretend portal
static volatile uint64_t g_figcmd[16], g_on_at[16], g_gamecmd;   // when the game last talked to a real figure / it was put on / any command
static uint64_t g_base;
#define JSET(x) do { __atomic_thread_fence(__ATOMIC_SEQ_CST); J.st = (x); } while (0)
#define JTALKS(x) ((x) == J_READ || (x) == J_WHO || (x) == J_WRITE || (x) == J_CHECK)

// every status report of the real portal, also those the game doesn't get: is the figure still the one that lies there since the start?
static void job_watch(uint32_t st) {
    uint32_t v = st >> (2 * J.idx) & 3;              // 1 = lies there, 3 = just put on, 2 = just lifted, 0 = empty
    if (J.st && (J.hide ? v != 1 : !(v & 1))) J.lost = 1;
}

// real status bits -> what the game may know about them
static uint32_t job_status(uint32_t st, uint64_t now) {
    static uint32_t was;
    for (int i = 0; i < 16; i++) if ((st >> (2 * i) & 1) && !(was >> (2 * i) & 1)) g_on_at[i] = now;
    was = st;
    uint32_t sh = 2 * J.idx;
    job_watch(st);
    if (J.hide) {
        st &= ~(3u << sh);
        if (J.out > 0) { st |= 2u << sh; J.out--; }
    } else if (J.in > 0) {
        if (st >> sh & 1) st |= 3u << sh;
        J.in--;
    }
    return st;
}

// a block command from the game for a real figure. 1 = it is hidden, answered here with "no figure"
static int job_block(const uint8_t *d, int len, uint64_t now) {
    if (!d || len < 3) return 0;
    g_gamecmd = now;
    if (d[0] != 'Q' && d[0] != 'W') return 0;
    int i = d[1] & 15;
    if (vfind(0x10 | i)) return 0;
    if (!J.hide || i != J.idx) { g_figcmd[i] = now; return 0; }
    uint8_t r[32];
    memset(r, 0, sizeof r);
    r[0] = d[0]; r[1] = i; r[2] = d[2];
    vqueue(r);
    logw("save to figure: game asked for %c block %02x of the hidden figure", d[0], d[2]);
    return 1;
}

// sends the next command, at most one at a time (game's portal thread)
static void job_pump(libusb_device_handle *h, uint64_t now) {
    static uint8_t c[32] __attribute__((aligned(32)));
    int st = J.st;
    if (!JTALKS(st) || J.lost || J.fail) return;
    if (J.wait) {
        if (now - J.sent < 400000) return;
        J.wait = 0;
        J.verify = 0;
        J.tries++;
    }
    if (J.tries > 8) { J.fail = 1; return; }
    if (now - g_gamecmd < 30000 && now - J.act < 300000) return;   // leave the portal a moment after the game's own command
    int w = st == J_WRITE && !J.verify, b = st == J_WRITE ? J.blk[J.pos] : J.pos, len = w ? 19 : 3;
    if (w && (b < 2 || b > 63 || b % 4 == 3)) { J.fail = 1; return; }
    memset(c, 0, sizeof c);
    c[0] = w ? 'W' : 'Q';
    c[1] = 0x10 | J.idx;
    c[2] = b;
    if (w) memcpy(c + 3, J.dat[J.pos], 16);
    J.sent = now;
    J.wait = 1;
    if (ORIG(I_CTRL, fn_ctrl)(h, 0x21, 0x09, 0x0200, 0, c, len, 2000) < 0) { J.wait = 0; J.tries++; }
}

// an answer from the real portal. 1 = it belongs to us, the game must not see it
static int job_reply(const uint8_t *b, uint64_t now) {
    if (!J.hide || (b[1] & 15) != J.idx) return 0;
    int st = J.st;
    if (!J.wait || !JTALKS(st) || b[2] != (st == J_WRITE ? J.blk[J.pos] : J.pos)) return 1;   // late answer: drop it
    if (b[0] == 'W') {
        if (st == J_WRITE && !J.verify) { J.verify = 1; J.act = now; J.wait = 0; }
        return 1;
    }
    if (st == J_WRITE && !J.verify) return 1;
    int ok = (b[1] & 0x10) != 0;
    if (st == J_WHO) {                               // blocks 0 and 1 = who it is
        if (!ok) J.tries++;
        else if (memcmp(b + 3, J.img + 16 * J.pos, 16) != 0) { J.tries++; J.other++; }
        else if (J.tries = 0, J.act = now, ++J.pos >= 2) { J.pos = J.verify = 0; JSET(J_WRITE); }
    } else if (st == J_WRITE) {
        J.verify = 0;
        if (ok && memcmp(b + 3, J.dat[J.pos], 16) == 0) { J.tries = 0; J.pos++; J.act = now; } else J.tries++;
        if (J.pos >= J.wn) { J.pos = 0; JSET(J_CHECK); }
    } else if (ok) {
        memcpy(J.img + 16 * J.pos, b + 3, 16);
        J.tries = 0; J.pos++; J.act = now;
        if (J.pos >= 64) { J.pos = 0; JSET(st == J_READ ? J_GOT : J_DONE); }
    } else J.tries++;
    J.wait = 0;
    return 1;
}

static int game_portal_index(void);
static int put_file(const char *path, const void *p, int n) {
    char tmp[64];
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    int fd = sceKernelOpen(tmp, 0x0001 | 0x0200 | 0x0400, 0777), w = -1;
    if (fd >= 0) { w = (int)sceKernelWrite(fd, p, n); sceKernelClose(fd); }
    return w == n && sceKernelRename(tmp, path) == 0;
}

static int g_jobid = -1;               // last job seen (-1 = haven't looked yet)
static void job_say(const char *state, int done, int of, const char *msg) {
    static char last[300];
    char t[300];
    int n = snprintf(t, sizeof t, "job=%d\nver=260\nmode=%d\nstate=%s\ndone=%d\nof=%d\nmsg=%s\nend\n", g_jobid, g_mode, state, done, of, msg);
    if (strcmp(t, last) == 0) return;
    if (put_file("/data/skylog/job.out", t, n)) strcpy(last, t);
}
static void job_end(void) {            // show the figure to the game again
    JSET(J_NONE);
    J.wait = 0;
    J.in = J.lost ? 0 : 3;
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    J.hide = 0;
}
static void job_error(const char *msg) {
    logw("save to figure: %s (state %d, block %d of %d)", msg, J.st, J.pos, J.wn);
    if (J.st == J_WRITE || J.st == J_CHECK) notify("Skylanders: Didnt finish but your figure still has a good save. Try again");
    if (J.st) job_end();
    job_say("error", 0, 0, msg);
}

static int job_load(void) {            // job.bin -> J.blk / J.dat
    static uint8_t b[16 + 17 * 64 + 1];
    int fd = sceKernelOpen("/data/skylog/job.bin", 0, 0), n = -1;
    if (fd >= 0) { n = (int)sceKernelRead(fd, b, sizeof b); sceKernelClose(fd); }
    if (n < 16 || memcmp(b, "SKYWRIT1", 8) != 0 || memcmp(b + 8, J.img, 4) != 0) return 0;
    int c = b[12] | b[13] << 8 | b[14] << 16 | b[15] << 24;
    if (c < 1 || c > 48 || n != 16 + 17 * c) return 0;
    for (int i = 0; i < c; i++) {
        int k = b[16 + 17 * i];
        if (k < 2 || k > 63 || k % 4 == 3) return 0;
        J.blk[i] = k;
        memcpy(J.dat[i], b + 17 + 17 * i, 16);
    }
    J.wn = c;
    return 1;
}

static void job_start(const char *what, uint64_t now) {
    if (strncmp(what, "read", 4) == 0) {
        if (J.st) job_end();
        if (g_mode != 1) { job_error(g_mode == 2 ? "needs the real portal" : "not ready yet"); return; }
        int n = 0, idx = 0;
        for (int i = 0; i < 16; i++) if (g_realst >> (2 * i) & 1) { n++; idx = i; }
        if (n != 1) { job_error(n ? "more than one real figure on the portal" : "no real figure on the portal"); return; }
        J.idx = idx; J.lost = J.fail = J.wait = J.in = 0; J.since = now;
        JSET(J_QUIET);
        logw("save to figure: reading the figure at index %d", idx);
        job_say("busy", 0, 64, "waiting for the game");
    } else if (strncmp(what, "write", 5) == 0) {
        if (J.st != J_HELD || J.lost) { job_error("the figure isn't on hold any more"); return; }
        if (!job_load()) { job_error("the list of blocks isn't right"); return; }
        J.pos = J.verify = J.tries = J.fail = J.wait = J.other = 0; J.act = now;
        logw("save to figure: writing %d blocks", J.wn);
        notify("Skylanders: Saving to your figure, dont lift it");
        JSET(J_WHO);
    } else {
        if (J.st) { logw("save to figure: stopped by the app"); job_end(); }
        job_say("ready", 0, 0, "");
    }
}

static void job_step(uint64_t now) {   // worker, every 0.2 s
    char b[200], *p;
    int fd = sceKernelOpen("/data/skylog/job.txt", 0, 0), n = -1;
    if (fd >= 0) { n = (int)sceKernelRead(fd, b, sizeof b - 1); sceKernelClose(fd); }
    int first = g_jobid == -1;                 // whatever is there now is left over from an earlier start
    if (first) g_jobid = 0;
    if (n > 0) {
        b[n] = 0;
        if (strncmp(b, "job=", 4) == 0 && strstr(b, "\nend") && (p = strstr(b, "\ndo="))) {
            int id = 0;
            for (char *q = b + 4; *q >= '0' && *q <= '9'; q++) id = (id * 10 + *q - '0') & 0xffffff;
            if (first) g_jobid = id;
            else if (id != g_jobid) { g_jobid = id; job_start(p + 4, now); }
        }
    }
    if (first) job_say("ready", 0, 0, "");
    int st = J.st;
    if (!st) return;
    if (game_portal_index() == -1) { J.lost = 1; job_error("the portal was unplugged"); return; }
    if (J.lost) { job_error("the figure was lifted"); return; }
    switch (st) {
    case J_QUIET:                              // the game is done with it: nothing asked for 1.5 s
        if (now - g_figcmd[J.idx] > 1500000 && now - g_on_at[J.idx] > 1500000) {
            J.out = 3; J.since = now;
            __atomic_thread_fence(__ATOMIC_SEQ_CST);
            J.hide = 1;
            JSET(J_HIDE);
        } else if (now - J.since > 20000000) job_error("the game is still busy with the figure");
        break;
    case J_HIDE:
        if (now - J.since > 600000) { J.pos = J.verify = J.tries = 0; J.act = now; JSET(J_READ); }
        break;
    case J_READ: case J_WHO: case J_WRITE: case J_CHECK:
        if (J.fail && st == J_WHO && J.other) job_error("another figure is on the portal now");
        else if (J.fail) job_error("the portal could not read or write the figure");
        else if (now - J.act > 5000000) job_error("no answer from the portal");
        else if (st == J_WHO) job_say("busy", 0, J.wn, "writing");
        else job_say("busy", J.pos, st == J_WRITE ? J.wn : 64, st == J_WRITE ? "writing" : st == J_READ ? "reading" : "checking");
        break;
    case J_GOT:
        if (!put_file("/data/skylog/figread.bin", J.img, 1024)) { job_error("can't write figread.bin"); break; }
        J.since = now;
        JSET(J_HELD);
        job_say("read", 64, 64, "");
        break;
    case J_HELD:
        if (now - J.since > 180000000) job_error("waited too long");
        break;
    case J_DONE:
        if (put_file("/data/skylog/figread.bin", J.img, 1024)) {
            logw("save to figure: done, %d blocks written and checked", J.wn);
            notify("Skylanders: Saved to your figure");
            job_end();
            job_say("done", J.wn, J.wn, "");
        } else job_error("can't write figread.bin");
        break;
    }
}

static void patch_status(uint8_t *b) {
    uint32_t st = b[1] | (uint32_t)b[2] << 8 | (uint32_t)b[3] << 16 | (uint32_t)b[4] << 24;
    g_realst = st;
    uint32_t real = st;                // (virtual figures keep away from a hidden one too)
    st = job_status(st, sceKernelGetProcessTime());
    real_status(st);
    for (int k = 0; k < NV; k++) {
        VFig *f = &g_v[k];
        if (!f->state) continue;
        uint32_t sh = 2 * f->idx;
        if ((real >> sh) & 3) {        // a real figure got the same index: drop ours here, the worker puts it back
            g_taken[f->idx & 15] = sceKernelGetProcessTime();
            f->state = 0;
            f->off_at = 1;
            logw("%s: real figure took index %d, moving", SL[k], f->idx);
            continue;
        }
        uint32_t v;
        if (f->state == 1) { v = f->added ? 3u : 1u; if (f->added) f->added--; }
        else if (f->removing) { v = 2u; f->removing--; }   // like the real portal: 'removed' a few times, then empty
        else v = 0;
        st |= v << sh;
    }
    b[1] = st; b[2] = st >> 8; b[3] = st >> 16; b[4] = st >> 24;
}

static char g_want[NV][200], g_wname[NV][64];
static uint64_t g_player_on[2];   // when a player last got a figure or half

// free portal index for slot k that keeps the order P1 < P1 bottom < P2 < P2 bottom; -1 = none
static int pick_index(int k) {
    int pref = k == ITEM ? 3 : 4 + RANK[k];
    for (int j = 0; j < 8; j++) {
        int c = j <= pref ? pref - j : j;          // preferred, then lower ones, then higher ones
        if ((g_realst >> (2 * c)) & 3) continue;   // real figure there
        int bad = 0;
        for (int o = 0; o < NV; o++) {
            if (o == k || !g_v[o].state) continue;
            if (g_v[o].idx == c) bad = 1;
            if (k != ITEM && o != ITEM && (RANK[o] < RANK[k]) != (g_v[o].idx < c)) bad = 1;
        }
        if (!bad) return c;
    }
    return -1;
}

static int place(int k) {
    VFig *f = &g_v[k];
    uint8_t img[1024];
    int rf = sceKernelOpen(g_want[k], 0, 0);
    int got = -1;
    if (rf >= 0) { got = (int)sceKernelRead(rf, img, sizeof img); sceKernelClose(rf); }
    int idx = got == 1024 ? pick_index(k) : -1;
    if (idx < 0) {
        if (got != 1024) logw("%s: can't read %s (%d)", SL[k], g_want[k], got);
        else logw("%s: no free portal index", SL[k]);
        g_want[k][0] = 0;
        return 0;
    }
    vl(); memcpy(f->img, img, 1024); vu();
    snprintf(f->path, sizeof f->path, "%s", g_want[k]);
    snprintf(f->name, sizeof f->name, "%s", g_wname[k][0] ? g_wname[k] : "figure");
    f->idx = idx;
    f->removing = 0;
    f->added = 2;
    f->off_at = 0;
    f->used = 0;
    f->state = 1;
    logw("%s: %s placed at index %d (id %d)", SL[k], f->name, idx, img[16] | img[17] << 8);
    return 1;
}

static void parse_portal(char *buf) {
    for (int k = 0; k < NV; k++) { g_want[k][0] = 0; g_wname[k][0] = 0; }
    char *line = buf;
    while (line && *line) {
        char *nl = strchr(line, '\n');
        if (nl) *nl = 0;
        size_t L = strlen(line);
        if (L && line[L - 1] == '\r') line[L - 1] = 0;
        if (line[0] == 'p' && line[1] >= '1' && line[1] < '1' + NV && line[2] == '=') {
            int k = line[1] - '1';
            char *v = line + 3, *bar = strchr(v, '|');
            if (bar) { *bar = 0; snprintf(g_wname[k], sizeof g_wname[k], "%s", bar + 1); }
            int dup = 0;
            for (int j = 0; j < NV; j++) if (strcmp(g_want[j], v) == 0) dup = 1;   // same save file twice: never
            if (!dup && strncmp(v, "/data/skylog/figs/", 18) == 0 && !strchr(v + 18, '/') && !strstr(v, "..") && strlen(v) < sizeof g_want[k]) strcpy(g_want[k], v);
        }
        line = nl ? nl + 1 : 0;
    }
#define WN(k) (g_want[k][0] ? g_wname[k] : "none")
    logw("portal.txt: P1=%s + %s P2=%s + %s Item=%s", WN(0), WN(3), WN(1), WN(4), WN(2));
}

// a block command ('Q' read, 'W' write) for one of our figures: answer it ourselves. 1 = done, 0 = not ours
static int vfig_command(const uint8_t *data, int len) {
    char hx[3 * 64 + 1];
    if (!data || len < 3 || !(data[0] == 'Q' || (data[0] == 'W' && len >= 19))) return 0;
    VFig *vf = vfind(0x10 | (data[1] & 15));
    uint8_t r[32];
    memset(r, 0, sizeof r);
    if (!vf) {
        uint64_t at = g_taken[data[1] & 15];
        if (data[0] != 'W' || !at || sceKernelGetProcessTime() - at > 1000000) return 0;
        r[0] = 'W'; r[1] = data[1] & 15; r[2] = data[2];      // "no figure there"
        vqueue(r);
        logw("W block=%02x for index %d dropped, a real figure is there now", data[2], data[1] & 15);
        return 1;
    }
    int blk = data[2] & 0x3f;
    const char *slot = SL[vf - g_v];
    r[0] = data[0]; r[1] = data[1]; r[2] = data[2];
    if (data[0] == 'Q') {
        r[1] = 0x10 | (data[1] & 15);
        vl(); memcpy(r + 3, vf->img + blk * 16, 16); vu();
        logw("%s Q block=%02x", slot, blk);
    } else if (blk == 0 || blk % 4 == 3) {
        hexs(hx, data + 3, 16);
        logw("%s W block=%02x IGNORED (id/key block) : %s", slot, blk, hx);
    } else {
        vl(); memcpy(vf->img + blk * 16, data + 3, 16); vf->dirty = 1; vf->used = 1; vu();
        hexs(hx, data + 3, 16);
        logw("%s W block=%02x : %s", slot, blk, hx);
    }
    vqueue(r);
    return 1;
}

static uint8_t g_lastB[2][64];
static int g_lastLenB[2] = {-1, -1}, g_repB[2];
static void log_report(unsigned char ep, int status, const uint8_t *b, int n) {
    int d = (ep & 0x80) ? 0 : 1;   // 0 = IN (portal -> game), 1 = OUT (game -> portal)
    const char *dn = d ? "OUT" : "IN ";
    // status reports ('S') carry a running counter in byte 5: ignore it when looking for changes
    int same = (n == g_lastLenB[d]) && b;
    if (same) for (int i = 0; i < n; i++) { if (b[0] == 'S' && i == 5) continue; if (b[i] != g_lastB[d][i]) { same = 0; break; } }
    if (same && status == 0) { g_repB[d]++; return; }
    char hx[3 * 64 + 1];
    hx[0] = 0;
    if (b) hexs(hx, b, n);
    if (g_repB[d]) logw("    (last %s repeated %d more times)", dn, g_repB[d]);
    logw("%s int ep=%02x status=%d n=%d : %s", dn, ep, status, n, hx);
    g_repB[d] = 0;
    g_lastLenB[d] = n;
    if (b) memcpy(g_lastB[d], b, n);
}

// A figure for player 2 that the game hasn't given to a player yet (no second
// controller, or player 1 is still making a character) becomes PLAYER 1 as soon as player 1's figure is lifted, even for the second a
// swap takes; the new player 1 then ends up as player 2. So a waiting player 2 figure is only on the portal together with player 1's.
static int p1_on(int keep) {   // is player 1's figure there (real ones count)? keep: and is none of it about to come off?
    int on = (g_realst & 0x55555555u) != 0;
    for (int k = 0; k < NV; k += BOTTOM) {
        if (g_v[k].state != 1) continue;
        if (keep && strcmp(g_v[k].path, g_want[k]) != 0) return 0;
        on = 1;
    }
    return on;
}

// one pass of the worker (every 0.2 s)
static void portal_step(uint64_t now) {
    static char last[4096], buf[4096];
    // 1) read the PC app's choice
    int fd = sceKernelOpen("/data/skylog/portal.txt", 0, 0);
    int n = -1;
    if (fd >= 0) { n = (int)sceKernelRead(fd, buf, sizeof buf - 1); sceKernelClose(fd); }
    if (n > 0) {
        buf[n] = 0;
        if (strstr(buf, "\nend") && strcmp(buf, last) != 0) { strcpy(last, buf); parse_portal(buf); }
    }
    char m[200];
    // 2) take off what is no longer wanted, and a waiting player 2 together with player 1 (same status report)
    #define PLAYING(k) (g_v[k].state == 1 && g_v[k].used)
    int hold = !p1_on(1) && !PLAYING(1) && !PLAYING(1 + BOTTOM);
    for (int k = 0; k < NV; k++) {
        VFig *f = &g_v[k];
        int held = hold && k % BOTTOM == 1 && strcmp(f->path, g_want[k]) == 0;
        if (f->state == 1 && (held || strcmp(f->path, g_want[k]) != 0)) {
            f->removing = 3;
            f->off_at = now;
            f->state = 2;
            logw("%s: taking off %s%s", SL[k], f->name, held ? " (waits for player 1)" : "");
            // popup for players only, and not again for the bottom half when the top comes off too
            int with_top = k >= BOTTOM && g_v[k - BOTTOM].state == 2 && g_v[k - BOTTOM].off_at == now;
            if (k != ITEM && !with_top && !held) { snprintf(m, sizeof m, "Skylanders: P%d %s taken off", k % BOTTOM + 1, f->name); notify(m); }
        }
        if (f->state == 2 && now - f->off_at > OFFWAIT(k)) f->state = 0;
    }
    // 3) save the game's writes (also right after a figure was taken off)
    for (int k = 0; k < NV; k++) {
        VFig *f = &g_v[k];
        if (!f->dirty || !f->path[0]) continue;
        uint8_t img[1024];
        vl(); memcpy(img, f->img, 1024); f->dirty = 0; vu();
        char tmp[210];
        snprintf(tmp, sizeof tmp, "%s.tmp", f->path);
        int wf = sceKernelOpen(tmp, 0x0001 | 0x0200 | 0x0400, 0777);   // O_WRONLY|O_CREAT|O_TRUNC
        int w = -1;
        if (wf >= 0) { w = (int)sceKernelWrite(wf, img, 1024); sceKernelFsync(wf); sceKernelClose(wf); }   // on disk before it takes the old one's place
        int rn = (w == 1024) ? sceKernelRename(tmp, f->path) : -1;
        logw("%s: saved %s (write %d, rename %d)", SL[k], f->name, w, rn);
        if (w != 1024 || rn != 0) f->dirty = 1;   // try again next pass
    }
    // 4) put on what is wanted
#define READY(k) (!g_v[k].state && !g_v[k].dirty && !(g_v[k].off_at > 1 && now - g_v[k].off_at < OFFWAIT(k)))
    if (g_want[ITEM][0] && READY(ITEM) && place(ITEM)) { snprintf(m, sizeof m, "Skylanders: Item = %s", g_v[ITEM].name); notify(m); }
    // players: player 1 first; both halves of a Swapper go on together; player 2 waits 1 s after player 1
    for (int p = 0; p < 2; p++) {
        int waiting = 0, put = 0;
        for (int k = p; k < NV; k += BOTTOM) {
            if (g_v[k].state == 1) continue;                      // already on (step 2 took off anything else)
            if (g_want[k][0] ? !READY(k) : g_v[k].state != 0) waiting = 1;
        }
        if (waiting) break;
        if (p == 1 && !p1_on(0)) {                                // never without player 1
            static int told;
            int wants = g_want[1][0] || g_want[1 + BOTTOM][0], off = g_v[1].state != 1 && g_v[1 + BOTTOM].state != 1;
            if (wants && off && !told) { logw("P2 waits for player 1"); notify("Skylanders: Player 2 waits till player 1 is on"); }
            told = wants && off;
            break;
        }
        for (int k = p; k < NV; k += BOTTOM) if (g_want[k][0] && !g_v[k].state) put += place(k);
        if (put) {
            g_player_on[p] = now;
            int top = g_v[p].state == 1, bot = g_v[p + BOTTOM].state == 1;
            snprintf(m, sizeof m, "Skylanders: P%d = %s%s%s", p + 1, top ? g_v[p].name : "", top && bot ? " + " : "",
                     bot ? g_v[p + BOTTOM].name : "");
            notify(m);
        }
        if (g_player_on[p] && now - g_player_on[p] < 1000000ULL) break;
    }
}
// ---------- pretend portal ----------
// When no real portal is plugged in, these take the place of the libSceUsbd calls the game makes: the game "finds" one
// Imaginators portal, and everything it says to it is answered here. libSceUsbd itself is not used at all then.
// Order of the talk (read from the game's code): R reset -> id; A 01 / A 00 / A 01 activate; then a status report per round, and
// one command per round (Q/W blocks, C/J/L/B/V lights and sound, S status). A status report must always say "active" (byte 6 bit 0),
// or the game starts over.
#define FAKE_US 4000    // + the game's own 15 ms pause = one report about every 19 ms, like the real portal
static volatile int g_fake;                             // 1 = the pretend portal is plugged in
static uint64_t g_fdev[32], g_fhnd[32];                 // "device" and "handle": the game only passes the addresses around
static libusb_device *g_flist[2];
static uint8_t g_fid[4] = {0x02, 0x0a, 0x05, 0x08};     // reset answer = portal version (replaced by the real portal's, once seen)
static uint8_t g_fcnt;                                  // status report counter
static struct libusb_transfer g_ft[4];
static int g_ftn;
static struct libusb_transfer *volatile g_fpend;        // the read the game is waiting for
struct libusb_endpoint_descriptor {                      // (the SDK header only names it) 0x20 bytes
    uint8_t bLength, bDescriptorType, bEndpointAddress, bmAttributes;
    uint16_t wMaxPacketSize;
    uint8_t bInterval, bRefresh, bSynchAddress;
    const unsigned char *extra;
    int32_t extra_length;
};
static struct libusb_endpoint_descriptor g_fep[2];
static struct libusb_interface_descriptor g_fif;
static struct libusb_interface g_fifs;
static struct libusb_config_descriptor g_fcfg;

// the game's own table: portal version bytes -> portal type (5 = Imaginators)
static int id_type(const uint8_t *b) {
    uint32_t v = (uint32_t)b[2] << 24 | (uint32_t)b[3] << 16 | (uint32_t)b[0] << 8 | b[1];
    if (v >= 0x05ff020bu) return 6;
    if (v >= 0x0400020au) return 5;
    if (v - 0x0300020au < 0xff0001u) return 4;
    if (v - 0x211u < 0xb) return 3;
    if (v - 0x200u < 10) return 2;
    return v - 0x13bu < 0xc5 ? 1 : 0;
}

static void fake_init(void) {
    g_fep[0].bLength = 7; g_fep[0].bDescriptorType = 5; g_fep[0].bEndpointAddress = 0x81; g_fep[0].bmAttributes = 3;
    g_fep[0].wMaxPacketSize = 64; g_fep[0].bInterval = 1;
    g_fep[1] = g_fep[0]; g_fep[1].bEndpointAddress = 0x02;
    g_fif.bLength = 9; g_fif.bDescriptorType = 4; g_fif.bNumEndpoints = 2; g_fif.bInterfaceClass = 3; g_fif.endpoint = g_fep;
    g_fifs.altsetting = &g_fif; g_fifs.num_altsetting = 1;
    g_fcfg.bLength = 9; g_fcfg.bDescriptorType = 2; g_fcfg.wTotalLength = 41; g_fcfg.bNumInterfaces = 1;
    g_fcfg.bConfigurationValue = 1; g_fcfg.bmAttributes = 0x80; g_fcfg.MaxPower = 150; g_fcfg.interface = &g_fifs;
}

static GAPI int32_t f_GetDeviceList(libusb_device ***list) {
    g_flist[0] = g_fake ? (libusb_device *)g_fdev : 0;
    g_flist[1] = 0;
    if (list) *list = g_flist;
    return g_fake ? 1 : 0;
}
static GAPI void f_FreeDeviceList(libusb_device **list, int32_t unref) { (void)list; (void)unref; }   // also: never free our own list
static GAPI int32_t f_GetDeviceDescriptor(libusb_device *dev, struct libusb_device_descriptor *d) {
    if (!d) return 0;
    memset(d, 0, sizeof *d);
    if (dev != (libusb_device *)g_fdev) return 0;       // some other device from an older list: not a portal
    d->bLength = 18; d->bDescriptorType = 1; d->bcdUSB = 0x0200; d->bMaxPacketSize0 = 64;
    d->idVendor = 0x1430; d->idProduct = 0x0150; d->bcdDevice = 0x0100;
    d->iManufacturer = 1; d->iProduct = 2; d->bNumConfigurations = 1;
    return 0;
}
static GAPI uint8_t f_GetBusNumber(libusb_device *dev) { (void)dev; return 1; }
static GAPI uint8_t f_GetDeviceAddress(libusb_device *dev) { (void)dev; return 0x55; }
static GAPI int32_t f_Open(libusb_device *dev, libusb_device_handle **h) {
    if (dev != (libusb_device *)g_fdev) return (int32_t)0x80240004;
    if (h) *h = (libusb_device_handle *)g_fhnd;
    logw("pretend portal: opened by the game");
    return 0;
}
static GAPI int32_t f_GetConfigDescriptor(libusb_device *dev, uint8_t i, struct libusb_config_descriptor **c) {
    (void)dev; (void)i;
    if (c) *c = &g_fcfg;
    return 0;
}
static GAPI int32_t f_FreeConfigDescriptor(struct libusb_config_descriptor *c) { (void)c; return 0; }
static GAPI int32_t f_KernelDriverActive(libusb_device_handle *h, int32_t n) { (void)h; (void)n; return 0; }
static GAPI int32_t f_ClaimInterface(libusb_device_handle *h, int32_t n) { (void)h; (void)n; return 0; }
static GAPI int32_t f_CheckConnected(libusb_device_handle *h) { (void)h; return 0; }                  // 0 = still there
static GAPI struct libusb_transfer *f_AllocTransfer(int32_t iso) {
    (void)iso;
    struct libusb_transfer *t = &g_ft[g_ftn++ & 3];
    memset(t, 0, sizeof *t);
    return t;
}
static GAPI void f_FillInterruptTransfer(struct libusb_transfer *t, libusb_device_handle *h, unsigned char ep, unsigned char *buf,
                                         int32_t len, libusb_transfer_cb_fn cb, void *ud, uint32_t to) {
    if (!t) return;
    t->dev_handle = h; t->endpoint = ep; t->type = 3; t->timeout = to; t->buffer = buf; t->length = len;
    t->callback = cb; t->user_data = ud;
}
static GAPI int32_t f_SubmitTransfer(struct libusb_transfer *t) { g_fpend = t; return 0; }

static void fake_command(const uint8_t *d, int len) {
    char hx[3 * 32 + 1];
    uint8_t r[32];
    hexs(hx, d, len > 32 ? 32 : len);
    logw("OUT to the pretend portal len=%d : %s", len, hx);
    memset(r, 0, sizeof r);
    r[0] = d[0];
    uint8_t a = len > 1 ? d[1] : 0, b = len > 2 ? d[2] : 0;
    switch (d[0]) {
    case 'R':                                           // reset: forget waiting answers, say who we are
        vl(); g_qh = g_qt = 0; vu();
        memcpy(r + 1, g_fid, 4);
        break;
    case 'A': r[1] = a; r[2] = 0xff; r[3] = 0x77; break;
    case 'M': r[1] = a; r[3] = 0x19; break;
    case 'J': break;
    case 'Q': case 'W': r[1] = a & 15; r[2] = b; break;   // no figure there: "0 blocks"
    default: return;                                    // S: the next status report is the answer; C, L, V, B: no answer
    }
    vqueue(r);
}
static GAPI int32_t f_ControlTransfer(libusb_device_handle *h, uint8_t rt, uint8_t rq, uint16_t v, uint16_t i,
                                      unsigned char *data, uint16_t len, uint32_t to) {
    (void)h; (void)v; (void)i; (void)to;
    if ((rt & 0x80) || rq != 0x09 || !data || !len) return len;
    if (!vfig_command(data, len)) fake_command(data, len);
    return len;
}
// one round: hand the game one report (a waiting answer, or the status with our figures in it)
static GAPI int32_t f_HandleEventsTimeout(void *tv) {
    (void)tv;
    sceKernelUsleep(FAKE_US);
    struct libusb_transfer *t = g_fpend;
    if (!t || !t->buffer || t->length < 32 || !t->callback) return 0;
    g_fpend = 0;
    uint8_t *b = t->buffer;
    memset(b, 0, t->length);
    if (!vpop(b)) {
        b[0] = 'S'; b[5] = ++g_fcnt; b[6] = 1;
        patch_status(b);
    }
    log_report(t->endpoint, 0, b, 32);
    t->status = 0;
    t->actual_length = 32;
    t->callback(t);                                     // the game asks for the next one in here
    return 0;
}

// ---------- hooks ----------
static int g_lastListCount = -12345;
static GAPI int32_t h_GetDeviceList(libusb_device ***list) {
    int32_t r = ORIG(I_LIST, fn_list)(list);
    if (r != g_lastListCount) { logw("DEVLIST count=%d", r); g_lastListCount = r; }
    return r;
}

static uint32_t g_seen[32];
static int g_nseen;
static GAPI int32_t h_GetDeviceDescriptor(libusb_device *dev, struct libusb_device_descriptor *d) {
    int32_t r = ORIG(I_DESC, fn_desc)(dev, d);
    if (r == 0 && d) {
        uint32_t key = ((uint32_t)d->idVendor << 16) | d->idProduct;
        int found = 0;
        for (int i = 0; i < g_nseen; i++) if (g_seen[i] == key) found = 1;
        if (!found && g_nseen < 32) {
            g_seen[g_nseen++] = key;
            char h[64];
            hexs(h, (const uint8_t *)d, 18);
            logw("DEVDESC vid=%04x pid=%04x bcdDevice=%04x : %s", d->idVendor, d->idProduct, d->bcdDevice, h);
        }
    }
    return r;
}

static GAPI int32_t h_Open(libusb_device *dev, libusb_device_handle **h) {
    int32_t r = ORIG(I_OPEN, fn_open)(dev, h);
    logw("OPEN ret=%d handle=%p", r, h ? (void *)*h : 0);
    return r;
}

static GAPI int32_t h_ClaimInterface(libusb_device_handle *h, int32_t n) {
    int32_t r = ORIG(I_CLAIM, fn_hi)(h, n);
    logw("CLAIM if=%d ret=%d", n, r);
    return r;
}

static GAPI int32_t h_KernelDriverActive(libusb_device_handle *h, int32_t n) {
    int32_t r = ORIG(I_KACT, fn_hi)(h, n);
    logw("KDRV_ACTIVE if=%d ret=%d", n, r);
    return r;
}

static GAPI int32_t h_DetachKernelDriver(libusb_device_handle *h, int32_t n) {
    int32_t r = ORIG(I_KDET, fn_hi)(h, n);
    logw("KDRV_DETACH if=%d ret=%d", n, r);
    return r;
}

static int32_t g_lastConn = -12345;
static GAPI int32_t h_CheckConnected(libusb_device_handle *h) {
    int32_t r = ORIG(I_CONN, fn_h)(h);
    if (r != g_lastConn) { logw("CONNECTED ret=%d", r); g_lastConn = r; }
    if (r == 0 && JTALKS(J.st)) {      // only for the portal the game uses
        int i = *(volatile int *)(g_base + 0x254094c);
        if (i >= 0 && i < 4 && *(libusb_device_handle *volatile *)(g_base + 0x2621d50 + 0x38 * i + 0x18) == h) job_pump(h, sceKernelGetProcessTime());
    }
    return r;
}

static GAPI int32_t h_ControlTransfer(libusb_device_handle *h, uint8_t rt, uint8_t rq, uint16_t v, uint16_t i,
                                 unsigned char *data, uint16_t len, uint32_t to) {
    char hx[3 * 64 + 1];
    int show = len > 64 ? 64 : len;
    if (!(rt & 0x80) && rq == 0x09 && (vfig_command(data, len) || job_block(data, len, sceKernelGetProcessTime()))) return len;
    if (!(rt & 0x80) && data) { hexs(hx, data, show); logw("OUT ctrl rt=%02x rq=%02x v=%04x i=%04x len=%u : %s", rt, rq, v, i, len, hx); }
    int32_t r = ORIG(I_CTRL, fn_ctrl)(h, rt, rq, v, i, data, len, to);
    if (rt & 0x80) {
        hx[0] = 0;
        if (data && r > 0) hexs(hx, data, r > 64 ? 64 : r);
        logw("IN  ctrl rt=%02x rq=%02x v=%04x i=%04x len=%u ret=%d : %s", rt, rq, v, i, len, r, hx);
    } else if (r < 0) {
        logw("    ctrl ret=%d (error)", r);
    }
    return r;
}

// Interrupt reads: our own callback goes in front of the game's; we log the data, then call the game's.
typedef struct { struct libusb_transfer *t; libusb_transfer_cb_fn cb; unsigned char ep; } Slot;
static Slot g_slots[16];

static GAPI void my_cb(struct libusb_transfer *t) {
    libusb_transfer_cb_fn cb = 0;
    unsigned char ep = 0;
    lk();
    for (int i = 0; i < 16; i++) if (g_slots[i].t == t) { cb = g_slots[i].cb; ep = g_slots[i].ep; break; }
    ulk();
    int n = t->actual_length;
    if (n < 0) n = 0;
    if (n > 64) n = 64;
    uint8_t *b = t->buffer;
    if (!ep) ep = t->endpoint;
    static uint8_t lastS[32];
    if (t->status == 0 && b && n >= 19 && (ep & 0x80) && (b[0] == 'Q' || b[0] == 'W') && job_reply(b, sceKernelGetProcessTime())) {
        if (t->length < 32 || !vpop(b)) memcpy(b, lastS, n < 32 ? n : 32);   // ours: the game gets the last status again (it skips those)
    } else if (t->status == 0 && b && n >= 19 && (ep & 0x80) && b[0] == 'Q') real_reply(b, sceKernelGetProcessTime());
    else if (t->status == 0 && b && n >= 8 && (ep & 0x80) && b[0] == 'S') {
        uint8_t r[32];
        job_watch(b[1] | (uint32_t)b[2] << 8 | (uint32_t)b[3] << 16 | (uint32_t)b[4] << 24);
        if (t->length >= 32 && vpop(r)) {
            memcpy(b, r, 32);              // our reply goes out in place of one status report
            t->actual_length = 32;
            n = 32;
        } else {
            patch_status(b);
            memcpy(lastS, b, n < 32 ? n : 32);
        }
    }
    log_report(ep, t->status, b, n);
    if (cb) cb(t);
}

static GAPI void h_FillInterruptTransfer(struct libusb_transfer *t, libusb_device_handle *h, unsigned char ep, unsigned char *buf,
                                    int32_t len, libusb_transfer_cb_fn cb, void *ud, uint32_t to) {
    int isnew = 1;
    lk();
    int free_i = -1;
    for (int i = 0; i < 16; i++) {
        if (g_slots[i].t == t) { g_slots[i].cb = cb; g_slots[i].ep = ep; isnew = 0; free_i = -2; break; }
        if (!g_slots[i].t && free_i == -1) free_i = i;
    }
    if (free_i >= 0) { g_slots[free_i].t = t; g_slots[free_i].cb = cb; g_slots[free_i].ep = ep; }
    ulk();
    if (isnew) logw("FILL int t=%p ep=%02x len=%d timeout=%u%s", (void *)t, ep, len, to, free_i == -1 ? " (no slot: not logged)" : "");
    ORIG(I_FILL, fn_fill)(t, h, ep, buf, len, (free_i == -1) ? cb : my_cb, ud, to);
}

static int g_submitErrs;
static GAPI int32_t h_SubmitTransfer(struct libusb_transfer *t) {
    // transfers filled before our hooks went in (or re-submitted without a new fill) still carry the game's callback:
    // put ours in front here as well
    if (t && t->callback && t->callback != my_cb) {
        int stored = 0;
        lk();
        for (int i = 0; i < 16 && !stored; i++) if (g_slots[i].t == t) { g_slots[i].cb = t->callback; g_slots[i].ep = t->endpoint; stored = 1; }
        for (int i = 0; i < 16 && !stored; i++) if (!g_slots[i].t) { g_slots[i].t = t; g_slots[i].cb = t->callback; g_slots[i].ep = t->endpoint; stored = 1; }
        ulk();
        if (stored) {
            logw("SUBMIT t=%p ep=%02x type=%d len=%d: logging it from now on", (void *)t, t->endpoint, t->type, t->length);
            t->callback = my_cb;
        }
    }
    int32_t r = ORIG(I_SUBMIT, fn_submit)(t);
    if (r != 0 && g_submitErrs < 20) { g_submitErrs++; logw("SUBMIT ret=%d (error)", r); }
    return r;
}

// ---------- table: game GOT slot (CUSA05158 01.00 JMPREL), symbol, our hook ----------
typedef struct { const char *name; uint64_t got; void *hook; } Hk;
static const Hk g_hk[NHOOKS] = {
    {"sceUsbdGetDeviceList",         0x253bb10, (void *)h_GetDeviceList},
    {"sceUsbdGetDeviceDescriptor",   0x253bb08, (void *)h_GetDeviceDescriptor},
    {"sceUsbdOpen",                  0x253bb30, (void *)h_Open},
    {"sceUsbdClaimInterface",        0x253bab8, (void *)h_ClaimInterface},
    {"sceUsbdKernelDriverActive",    0x253bb28, (void *)h_KernelDriverActive},
    {"sceUsbdDetachKernelDriver",    0x253bac8, (void *)h_DetachKernelDriver},
    {"sceUsbdCheckConnected",        0x253bab0, (void *)h_CheckConnected},
    {"sceUsbdControlTransfer",       0x253bac0, (void *)h_ControlTransfer},
    {"sceUsbdFillInterruptTransfer", 0x253bad8, (void *)h_FillInterruptTransfer},
    {"sceUsbdSubmitTransfer",        0x253bb38, (void *)h_SubmitTransfer},
};
static int lazy(uint64_t v) { return (v >> 32) == 0xeffffffeULL; }

// Follow plain jumps (jmp rel32 / jmp [rip+x]) to the real code, then check the first 14 bytes can be copied safely.
static uint64_t follow(uint64_t a) {
    for (int k = 0; k < 4 && readable(a, 16); k++) {
        const uint8_t *p = (const uint8_t *)a;
        if (p[0] == 0xE9) { a = a + 5 + *(const int32_t *)(p + 1); continue; }
        if (p[0] == 0xFF && p[1] == 0x25) {
            uint64_t slot = a + 6 + *(const int32_t *)(p + 2);
            if (!readable(slot, 8)) return 0;
            a = *(const uint64_t *)slot;
            continue;
        }
        return a;
    }
    return 0;
}

// ---------- own detour (1.05): like GoldHEN's x64 detour, but it can move call/jmp/jcc in the first bytes ----------
// (1.04 log: 9 of the 10 libSceUsbd functions start "push rbp; mov rbp,rsp; call X; ...", which GoldHEN can't copy.)
static uint8_t *g_stubs;
static int g_stubUsed;
typedef struct { uint64_t at; int n; uint8_t saved[32]; } Patch;   // what we changed in memory, to put it back on unload
static Patch g_patch[48];
static int g_npatch;

static int emit_jmp(uint8_t *o, uint64_t t) {   // jmp [rip+0] ; dq t   (14 bytes)
    o[0] = 0xFF; o[1] = 0x25; o[2] = o[3] = o[4] = o[5] = 0;
    memcpy(o + 6, &t, 8);
    return 14;
}

// copies whole instructions from fn until >= 14 bytes, moving relative ones; adds a jump back. returns bytes taken or < 0
static int build_stub(uint64_t fn, uint8_t *out, int *outlen) {
    if (!readable(fn, 48)) return -1;
    int n = 0, o = 0;
    while (n < 14) {
        const uint8_t *p = (const uint8_t *)(fn + n);
        hde64s hs;
        uint32_t l = hde64_disasm((void *)p, &hs);
        if (hs.flags & F_ERROR) return -2;
        if ((hs.flags & F_MODRM) && hs.modrm_mod == 0 && hs.modrm_rm == 5) return -4;   // rip-relative data: not moved
        uint64_t next = fn + n + l;
        if (hs.flags & F_RELATIVE) {
            if (p[0] == 0xE8 && l == 5) {                   // call rel32 -> call [rip+2]; jmp +8; dq target
                uint64_t t = next + *(const int32_t *)(p + 1);
                const uint8_t c[8] = {0xFF, 0x15, 2, 0, 0, 0, 0xEB, 8};
                memcpy(out + o, c, 8);
                memcpy(out + o + 8, &t, 8);
                o += 16;
            } else if (p[0] == 0xE9 && l == 5) {            // jmp rel32
                o += emit_jmp(out + o, next + *(const int32_t *)(p + 1));
            } else if (p[0] == 0xEB && l == 2) {            // jmp rel8
                o += emit_jmp(out + o, next + (int8_t)p[1]);
            } else if (p[0] >= 0x70 && p[0] <= 0x7F && l == 2) {   // jcc rel8 -> opposite jcc over an absolute jmp
                out[o++] = p[0] ^ 1;
                out[o++] = 14;
                o += emit_jmp(out + o, next + (int8_t)p[1]);
            } else if (p[0] == 0x0F && p[1] >= 0x80 && p[1] <= 0x8F && l == 6) {   // jcc rel32
                out[o++] = (0x70 | (p[1] & 0xF)) ^ 1;
                out[o++] = 14;
                o += emit_jmp(out + o, next + *(const int32_t *)(p + 2));
            } else {
                return -3;
            }
        } else {
            if (hs.opcode == 0xC3 || hs.opcode == 0xCC) return -5;   // function ends too soon
            memcpy(out + o, p, l);
            o += l;
        }
        n += l;
    }
    if (n > 32) return -6;
    o += emit_jmp(out + o, fn + n);
    *outlen = o;
    return n;
}

// writes a jump to hook over n (>= 14) bytes at fn and remembers the old bytes
static int put_jump(uint64_t fn, int n, void *hook) {
    if (g_npatch >= 48 || n < 14 || n > 32) return 0;
    uint8_t patch[32];
    emit_jmp(patch, (uint64_t)hook);
    memset(patch + 14, 0x90, n - 14);
    if (sceKernelMprotect((void *)fn, n, VM_PROT_ALL) != 0) return 0;
    Patch *q = &g_patch[g_npatch];
    q->at = fn;
    q->n = n;
    memcpy(q->saved, (const void *)fn, n);
    g_npatch++;
    // hot-patch order: park the start on "jmp self" (2-byte store), write the rest, then put the real first 2 bytes
    volatile uint16_t *head = (volatile uint16_t *)fn;
    *head = 0xFEEB;
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    memcpy((uint8_t *)fn + 2, patch + 2, n - 2);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    *head = (uint16_t)(patch[0] | (patch[1] << 8));
    return 1;
}

static void undo_jumps(void) {   // newest first
    while (g_npatch > 0) {
        Patch *q = &g_patch[--g_npatch];
        volatile uint16_t *head = (volatile uint16_t *)q->at;
        *head = 0xFEEB;
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
        memcpy((uint8_t *)q->at + 2, q->saved + 2, q->n - 2);
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
        *head = (uint16_t)(q->saved[0] | (q->saved[1] << 8));
    }
}

// The game's portal thread must not be inside one of the functions while we change them: most are "push; mov; call <the work>; ...",
// so a thread coming back from <the work> would land in the middle of our jump. (2.50; before, a start could crash by bad luck.)
// Its USB code runs under its own lock, except the wait for a report (0.2 s at most, also the place where it asks for the next one):
// take the lock, give it 0.3 s to come out of that wait, and it is parked until we let go.
static int hold_game(void) {
    int r = scePthreadMutexLock((OrbisPthreadMutex *)(g_base + 0x2621e78));
    if (r == 0) sceKernelUsleep(300000);
    return r;
}
static void let_game_go(int r) { if (r == 0) scePthreadMutexUnlock((OrbisPthreadMutex *)(g_base + 0x2621e78)); }

static int install(int i, uint64_t fn, void *hook) {
    uint8_t buf[160];
    int sl = 0;
    int n = build_stub(fn, buf, &sl);
    if (n < 14) return n;
    if (!g_stubs) {
        void *m = 0;
        if (sceKernelMmap(0, 0x4000, VM_PROT_ALL, 0x1000 | 0x2, -1, 0, &m) < 0 || !m) return -7;
        g_stubs = (uint8_t *)m;
    }
    if (g_stubUsed + sl > 0x4000) return -8;
    uint8_t *stub = g_stubs + g_stubUsed;
    memcpy(stub, buf, sl);
    g_stubUsed += (sl + 15) & ~15;
    g_orig[i] = stub;                       // the original is ready before the jump goes in
    if (!put_jump(fn, n, hook)) { g_orig[i] = 0; return -9; }
    return n;
}

static int install_all(const uint64_t *target, int *res) {
    int ok = 0, held = hold_game();
    for (int i = 0; i < NHOOKS; i++) {
        res[i] = target[i] ? install(i, target[i], g_hk[i].hook) : 0;
        if (res[i] >= 14) ok++;
    }
    let_game_go(held);
    if (held != 0) logw("could not hold the game's portal thread (0x%x)", held);
    return ok;
}

// ---------- pretend portal: which calls it takes over ----------
// plt = the game's 16-byte jump entry for the import (CUSA05158 01.00), used only if the library code can't take a jump
typedef struct { const char *name; uint64_t plt, got; void *hook; } Fk;
#define NFAKE 16
static const Fk g_fk[NFAKE] = {   // the last three are the ones the game calls all the time; GetDeviceList goes last (see fake_install)
    {"sceUsbdGetBusNumber",          0x19b7f38, 0x253baf0, (void *)f_GetBusNumber},
    {"sceUsbdGetDeviceAddress",      0x19b7f58, 0x253bb00, (void *)f_GetDeviceAddress},
    {"sceUsbdOpen",                  0x19b7fb8, 0x253bb30, (void *)f_Open},
    {"sceUsbdGetConfigDescriptor",   0x19b7f48, 0x253baf8, (void *)f_GetConfigDescriptor},
    {"sceUsbdFreeConfigDescriptor",  0x19b7f18, 0x253bae0, (void *)f_FreeConfigDescriptor},
    {"sceUsbdKernelDriverActive",    0x19b7fa8, 0x253bb28, (void *)f_KernelDriverActive},
    {"sceUsbdClaimInterface",        0x19b7ec8, 0x253bab8, (void *)f_ClaimInterface},
    {"sceUsbdCheckConnected",        0x19b7eb8, 0x253bab0, (void *)f_CheckConnected},
    {"sceUsbdAllocTransfer",         0x19b7e98, 0x253baa0, (void *)f_AllocTransfer},
    {"sceUsbdFillInterruptTransfer", 0x19b7f08, 0x253bad8, (void *)f_FillInterruptTransfer},
    {"sceUsbdSubmitTransfer",        0x19b7fc8, 0x253bb38, (void *)f_SubmitTransfer},
    {"sceUsbdHandleEventsTimeout",   0x19b7f88, 0x253bb18, (void *)f_HandleEventsTimeout},
    {"sceUsbdControlTransfer",       0x19b7ed8, 0x253bac0, (void *)f_ControlTransfer},
    {"sceUsbdGetDeviceDescriptor",   0x19b7f68, 0x253bb08, (void *)f_GetDeviceDescriptor},
    {"sceUsbdFreeDeviceList",        0x19b7f28, 0x253bae8, (void *)f_FreeDeviceList},
    {"sceUsbdGetDeviceList",         0x19b7f78, 0x253bb10, (void *)f_GetDeviceList},
};

// bytes at fn that a 14-byte jump may replace when the original is never needed again: whole instructions, and if the function
// ends earlier only filler may follow. < 0 = no room
static int room(uint64_t fn) {
    if (!readable(fn, 48)) return -1;
    int n = 0, ended = 0;
    while (n < 14) {
        const uint8_t *p = (const uint8_t *)(fn + n);
        hde64s hs;
        uint32_t l = hde64_disasm((void *)p, &hs);
        if (hs.flags & F_ERROR) return -2;
        int filler = p[0] == 0x90 || p[0] == 0xCC || (hs.opcode == 0x0F && hs.opcode2 == 0x1F) || (p[0] == 0x66 && l == 2 && p[1] == 0x90);
        if (ended && !filler) return -5;
        if (hs.opcode == 0xC3 || hs.opcode == 0xC2 || p[0] == 0xE9 || p[0] == 0xEB || (p[0] == 0xFF && (p[1] & 0x38) == 0x20)) ended = 1;
        n += l;
    }
    return n > 32 ? -6 : n;
}

static int fake_install(int usbd) {
    uint64_t at[NFAKE];
    int n[NFAKE];
    // 1) look only: every call must have a place for the jump, or nothing is changed
    for (int i = 0; i < NFAKE; i++) {
        void *ds = 0;
        sceKernelDlsym(usbd, g_fk[i].name, &ds);
        at[i] = ds ? follow((uint64_t)ds) : 0;
        char hx[3 * 24 + 1];
        strcpy(hx, "unreadable");
        if (at[i] && readable(at[i], 24)) hexs(hx, (const uint8_t *)at[i], 24);
        n[i] = at[i] ? room(at[i]) : -1;
        for (int j = 0; j < i; j++) if (at[j] == at[i]) n[i] = -10;       // two names for the same code
        logw("pretend: %-28s dlsym=%p code=0x%lx room=%d : %s", g_fk[i].name, ds, (unsigned long)at[i], n[i], hx);
        if (n[i] >= 14) continue;
        at[i] = g_base + g_fk[i].plt;                                      // the game's own jump entry: jmp [slot]; push; jmp
        const uint8_t *p = (const uint8_t *)at[i];
        if (!readable(at[i], 16) || p[0] != 0xFF || p[1] != 0x25 || at[i] + 6 + *(const int32_t *)(p + 2) != g_base + g_fk[i].got) {
            logw("pretend: %s has no place for our jump, giving up (nothing was changed)", g_fk[i].name);
            return 0;
        }
        n[i] = 16;
        logw("pretend: %s through the game's jump entry 0x%lx", g_fk[i].name, (unsigned long)at[i]);
    }
    // 2) FreeDeviceList before GetDeviceList: the game must never free our list with the real function
    int bad = -1, held = hold_game();
    for (int i = 0; i < NFAKE && bad < 0; i++) if (!put_jump(at[i], n[i], g_fk[i].hook)) bad = i;
    if (bad >= 0) undo_jumps();
    let_game_go(held);
    if (held != 0) logw("pretend: could not hold the game's portal thread (0x%x)", held);
    if (bad >= 0) logw("pretend: could not change %s, everything put back", g_fk[bad].name);
    return bad < 0;
}

// ---------- the game's own portal data (read only) ----------
static int game_portal_index(void) { return *(volatile int *)(g_base + 0x254094c); }   // -1 = no portal in use
static uint8_t *game_portal(void) {                                                     // its portal object
    uint64_t a = *(volatile uint64_t *)(g_base + 0x259f000);
    return a && readable(a, 0x180) ? (uint8_t *)a : 0;
}
static int game_needs_type(void) {                                                      // portal type the game asks for
    uint64_t a = *(volatile uint64_t *)(g_base + 0x26565e0);
    return a && readable(a + 0x130, 4) ? *(volatile int *)(a + 0x130) : -1;
}

static void learn_portal_id(void) {   // real portal in use: remember its version bytes for days without it
    uint8_t *o = game_portal();
    if (!o) return;
    uint32_t v = *(volatile uint32_t *)(o + 0x38);
    uint8_t b[4] = {v >> 8, v, v >> 24, v >> 16};
    logw("real portal: version %02x %02x %02x %02x, type %d, game needs type %d", b[0], b[1], b[2], b[3], *(volatile int *)(o + 0x3c), game_needs_type());
    if (id_type(b) < 4) return;
    int fd = sceKernelOpen("/data/skylog/portalid.bin", 0x0001 | 0x0200 | 0x0400, 0777);
    if (fd >= 0) { sceKernelWrite(fd, b, 4); sceKernelClose(fd); }
}

static void choose_portal_id(void) {
    uint8_t b[4];
    int need = game_needs_type();
    int fd = sceKernelOpen("/data/skylog/portalid.bin", 0, 0), got = -1;
    if (fd >= 0) { got = (int)sceKernelRead(fd, b, 4); sceKernelClose(fd); }
    if (got == 4 && id_type(b) >= 4) memcpy(g_fid, b, 4);
    if (need > id_type(g_fid)) { g_fid[2] = 0x06; g_fid[3] = 0x00; }        // newest type the game knows
    logw("pretend portal: version %02x %02x %02x %02x (%s), type %d, game needs type %d", g_fid[0], g_fid[1], g_fid[2], g_fid[3],
         got == 4 ? "from the real portal" : "built in", id_type(g_fid), need);
}

static void watch_game(uint64_t now) {   // first 10 minutes: how far the game gets with the pretend portal
    static uint64_t t0;
    static int last = -1, done;
    if (!t0) t0 = now;
    if (done || now - t0 > 600000000ULL) return;
    uint8_t *o = game_portal();
    if (!o) return;
    int st = *(volatile int *)(o + 0x50), on = o[0x99], small = st >= 0xc ? 0xc : st;   // 0xc and up = running
    if (small != last) { last = small; logw("game: portal state %d, active %d, type %d, index %d", st, on, *(volatile int *)(o + 0x3c), game_portal_index()); }
    if (st >= 0xc && on) { done = 1; logw("game: pretend portal accepted"); notify("Skylanders: Fake Portal Connected"); }
}

// ---------- when to start ----------
// The game's portal thread (0x3e78a0) loads libSceUsbd, makes its lock, calls sceUsbdInit and only then sets this byte; from there on
// it looks for a portal every round. So nothing has to be guessed by time: byte set = library there, lock there, safe to park it.
#define GAME_USB_RUNS (*(volatile uint8_t *)(g_base + 0x264ce10) == 1)
static uint64_t g_st0, g_ssince;
static int g_sseen;
// 0 = wait, 1 = real portal, 2 = no portal (use the pretend one). Called every 0.25 s, only looks.
static int start_rule(uint64_t now, int careful) {
    static const char *const W[4] = {"game's portal code not running yet", "real portal, running", "no portal", "real portal, still starting"};
    uint8_t *o = GAME_USB_RUNS ? game_portal() : 0;
    int idx = game_portal_index(), st = o ? *(volatile int *)(o + 0x50) : -1;
    int w = !o ? 0 : idx == -1 ? 2 : st >= 0xc && o[0x99] ? 1 : 3;
    if (!g_st0) g_st0 = g_ssince = now;
    if (w != g_sseen) { g_sseen = w; g_ssince = now; logw("start: %s (state %d, index %d)", W[w], st, idx); }
    if (careful && now - g_st0 < 60000000ULL) return 0;
    uint64_t d = now - g_ssince;
    if (w == 2 && d >= 5000000) return 2;              // a plugged-in portal is found in the first round; 5 s to be sure
    if (w == 1 && d >= 2000000) return 1;              // talked to and calm
    if (w == 3 && d >= 20000000) return 1;             // found, but the game doesn't use it yet (as before 2.70: go anyway)
    return 0;
}

// Safety net: if the game ever dies or hangs right after a start, the next start is a careful one (waits 60 s) by itself.
// Once a careful start went fine for 20 s, the next one is fast again. /data/skylog/start.txt: 0 fine, 1 a fast start isn't proven yet,
// 2 a careful start isn't proven yet (anything but 0 at load = careful this time)
static int g_smark;
static uint64_t g_schanged;      // when the code was changed
static int mark_read(void) {
    char c = '0';
    int fd = sceKernelOpen("/data/skylog/start.txt", 0, 0);
    if (fd >= 0) { if (sceKernelRead(fd, &c, 1) != 1) c = '0'; sceKernelClose(fd); }
    return c >= '0' && c <= '3' ? c - '0' : 0;
}
static void mark_write(int v) {
    char c = '0' + v;
    int fd = sceKernelOpen("/data/skylog/start.txt", 0x0001 | 0x0200 | 0x0400, 0777);
    if (fd >= 0) { sceKernelWrite(fd, &c, 1); sceKernelFsync(fd); sceKernelClose(fd); }   // on disk before anything can hang
    g_smark = v;
}
static int start_careful(void) {                       // at load: 1 = careful, wait 60 s this time
    g_smark = mark_read();
    if (g_smark) { logw("start: last start didn't finish, careful this time"); return 1; }
    return 0;
}
static void start_changing(int careful) { mark_write(careful ? 2 : 1); }   // right before code is changed
static void start_proven(uint64_t now, int careful) {  // 20 s later and still alive
    if (!g_smark) return;
    if (!g_schanged) g_schanged = now;
    if (now - g_schanged >= 20000000ULL) { mark_write(0); logw(careful ? "start: careful start went fine, the next one is fast again" : "start: fast start went fine"); }
}

//TEST-END

static void *worker(void *arg) {
    job_say("starting", 0, 0, "");
    // 1) wait until the game's portal code runs and it's clear whether there is a real portal (see start_rule)
    int careful = start_careful(), what, pretend;
    while (!(what = start_rule(sceKernelGetProcessTime(), careful))) {
        if (sceKernelGetProcessTime() - g_t0 > 600000000ULL) { logw("worker: game never looked for a portal in 10 min: giving up"); notify("Skylanders: The game never used the portal, plugin is off"); return 0; }
        sceKernelUsleep(250000);
    }
    pretend = what == 2;
    logw("worker: %s, %s start; reading where the calls go", pretend ? "NO real portal" : "real portal in use", careful ? "careful" : "fast");

    // 2) read-only: modules, and each slot's real target
    OrbisKernelModule mods[256];
    size_t nm = 0;
    int usbd = -1;
    if (sceKernelGetModuleList(mods, 256, &nm) == 0) {
        for (size_t i = 0; i < nm && i < 256; i++) {
            OrbisKernelModuleInfo mi;
            memset(&mi, 0, sizeof mi);
            mi.size = sizeof mi;
            if (sceKernelGetModuleInfo(mods[i], &mi) != 0) continue;
            logw("module %3d %-40s seg0=%p size=0x%x", (int)mods[i], mi.name, mi.segmentInfo[0].address, mi.segmentInfo[0].size);
            if (strstr(mi.name, "libSceUsbd")) usbd = (int)mods[i];
        }
    }
    if (pretend) {
        if (usbd < 0) { logw("pretend: libSceUsbd not found"); notify("Skylanders: Couldnt start the fake portal, check the log"); return 0; }
        fake_init();
        choose_portal_id();
        start_changing(careful);
        if (!fake_install(usbd)) {
            mark_write(0);
            notify("Skylanders: Couldnt start the fake portal, check the log");
            return 0;
        }
        logw("pretend portal: all %d calls taken over, plugging it in", NFAKE);
        g_fake = 1;
        g_mode = 2;
        notify("Skylanders: No real portal found");
        g_rdirty = 1;
        for (;;) {
            uint64_t now = sceKernelGetProcessTime();
            start_proven(now, careful);
            watch_game(now);
            portal_step(now);
            real_step(now);
            job_step(now);
            sceKernelUsleep(200000);
        }
    }
    int learned = 0;
    uint64_t target[NHOOKS];
    for (int i = 0; i < NHOOKS; i++) {
        uint64_t g = *(volatile uint64_t *)(g_base + g_hk[i].got);
        void *ds = 0;
        if (usbd >= 0) sceKernelDlsym(usbd, g_hk[i].name, &ds);
        uint64_t t = lazy(g) ? (uint64_t)ds : g;   // prefer what the game really calls
        uint64_t f = t ? follow(t) : 0;
        char hx[3 * 16 + 1];
        strcpy(hx, "unreadable");
        if (f && readable(f, 16)) hexs(hx, (const uint8_t *)f, 16);
        logw("slot %-29s game=0x%lx dlsym=%p -> code=0x%lx : %s", g_hk[i].name, (unsigned long)g, ds, (unsigned long)f, hx);
        target[i] = f;
    }

    // 3) hooks (own detour, see install)
    start_changing(careful);
    int res[NHOOKS], ok = install_all(target, res);
    for (int i = 0; i < NHOOKS; i++) {
        if (!target[i]) { logw("hook %-29s skipped (no target)", g_hk[i].name); continue; }
        int s = res[i];
        char hx[3 * 32 + 1];
        hx[0] = 0;
        if (s >= 14) hexs(hx, (const uint8_t *)g_orig[i], 32);
        logw("hook %-29s %s (%d)  stub: %s", g_hk[i].name, s >= 14 ? "ON" : "skipped", s, hx);
    }
    notify(ok < NHOOKS ? "Skylanders: Couldnt start, check the log" : "Skylanders: App is Connected");
    logw("worker: done, %d/%d hooks", ok, NHOOKS);
    if (ok < NHOOKS) { mark_write(0); logw("virtual figures: not all hooks on, staying off"); return 0; }
    g_rdirty = 1;   // start with an empty real.bin
    g_mode = 1;
    for (;;) {
        uint64_t now = sceKernelGetProcessTime();
        start_proven(now, careful);
        uint8_t *o = learned ? 0 : game_portal();
        if (o && *(volatile int *)(o + 0x50) >= 0xc) { learned = 1; learn_portal_id(); }
        portal_step(now);
        real_step(now);
        job_step(now);
        sceKernelUsleep(200000);
    }
    return 0;
}

// ---------- plugin entry: only checks the game and starts the worker; touches nothing ----------
s32 attr_public plugin_load(s32 argc, const char *argv[]) {
    g_t0 = sceKernelGetProcessTime();
    sceKernelMkdir("/data/skylog", 0777);
    g_fd = sceKernelOpen("/data/skylog/log.txt", 0x0001 | 0x0200 | 0x0400, 0777);   // O_WRONLY | O_CREAT | O_TRUNC
    logw("=== skylog 2.82 start (pid %d)", getpid());
    struct proc_info pi;
    memset(&pi, 0, sizeof pi);
    int r = sys_sdk_proc_info(&pi);
    char ver[8] = {0};
    memcpy(ver, pi.version, 6);
    logw("proc_info ret=%d title=%.16s version=%s base=0x%lx", r, pi.titleid, ver, (unsigned long)pi.base_address);
    if (r != 0 || strncmp(pi.titleid, "CUSA05158", 9) != 0 || strncmp(ver, "01.00", 5) != 0 ||
        !readable(pi.base_address + 0x253baa0, 0xa0)) {
        logw("not CUSA05158 01.00 (or slots unreadable): doing nothing");
        return 0;
    }
    g_base = pi.base_address;
    OrbisPthread th;
    int t = scePthreadCreate(&th, NULL, worker, NULL, "skylog");
    logw("worker thread start ret=%d (hooks come when the game's portal code runs)", t);
    return 0;
}

s32 attr_public plugin_unload(s32 argc, const char *argv[]) {
    logw("=== skylog stop");
    g_fake = 0;
    undo_jumps();
    if (g_fd >= 0) sceKernelClose(g_fd);
    g_fd = -1;
    return 0;
}

s32 attr_module_hidden module_start(s64 argc, const void *args) { return 0; }
s32 attr_module_hidden module_stop(s64 argc, const void *args) { return 0; }
