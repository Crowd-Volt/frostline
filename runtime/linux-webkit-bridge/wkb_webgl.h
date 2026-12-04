/* wkb_webgl.h: WebKit helper roles and the WebGL settings (run.py --webgl, launch variant webgl), POSIX only, so
 * canon/stack/runner/tests/test_webgl.py builds and runs it with the host cc. webkit_bridge.m uses it.
 *
 * Roles: wkb_helpers is the one bundle-ID -> executable table (wkb_appex_for picks the helper's executable with it), and a
 * helper's role comes from the same entry, so app-derived identities (<app id>.GPU, ...) get the same role as WebKit's own.
 *
 * WebGL: WebKit composites WebGL only from its GPU process (in WebContent, GraphicsContextGLCocoa has no layer contents display
 * delegate; MEASURED webgl lane round 2), and only through remote-rendering backing stores (DOM rendering in the GPU process;
 * round 3). So with WebGL on, only the GPU helper loads the Indium Metal layer, in its WebGL mode (FROSTLINE_INDIUM_WEBGL,
 * runtime/indium-metal/fl_webgl.h). The decision and every path come from the runner's WebGL receipt, never from the app's
 * environment: the UI process reads it once at load (wkb_webgl_load), from a file the runner wrote into this run's control
 * folder (R/control/<run>/webgl/receipt), with Linux calls on pinned O_PATH|O_NOFOLLOW directory descriptors. What is enforced:
 * - the receipt (and a dev overlay's layer copy next to it) is a control file: a launch-user file the launch's Landlock domain
 *   refuses to open for writing although its mode allows it, so it lies under no guest write root (wkb_webgl_control_file);
 *   a receipt the guest wrote, or one in any folder it can write, is refused;
 * - the layer and the Vulkan files are the kit's own runtime additions (/opt/frostline/...): root-owned files under a
 *   root-owned chain nobody else may write (wkb_webgl_kit_file). The launch user cannot change them or any directory above
 *   them, so the GPU helper's dyld (the layer) and Indium (the Vulkan files, through its own pinned descriptor) load exactly
 *   the files checked here. The guest-writable prefix (its runtime-resources mount included) is never named. The receipt:
 *     frostline-webgl/1
 *     layer=/Volumes/SystemRoot/<kit or control path>/libFrostlineIndiumMetal.dylib   the layer the GPU helper inserts
 *     vulkan_dir=<kit path>                                                   Vulkan loader, lavapipe and its manifest
 *     msl_cache=<host path>                                                   optional: the flmslc cache (MSL source compiler)
 */
#ifndef WKB_WEBGL_H
#define WKB_WEBGL_H
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum wkb_role { WKB_ROLE_WEBCONTENT = 1, WKB_ROLE_NETWORKING, WKB_ROLE_GPU };
struct wkb_helper { const char *suffix, *appex, *exe; enum wkb_role role; };
/* System helper identities (MEASURED: ExtensionKit/Extensions Info.plists); app-derived ids end in the same suffixes. */
static const struct wkb_helper wkb_helpers[] = {
    {".WebContent.CaptivePortal", "WebContentCaptivePortalExtension.appex", "com.apple.WebKit.WebContent.CaptivePortal", WKB_ROLE_WEBCONTENT},
    {".WebContent.EnhancedSecurity", "WebContentEnhancedSecurityExtension.appex", "com.apple.WebKit.WebContent.EnhancedSecurity", WKB_ROLE_WEBCONTENT},
    {".WebContent", "WebContentExtension.appex", "com.apple.WebKit.WebContent", WKB_ROLE_WEBCONTENT},
    {".Networking", "NetworkingExtension.appex", "com.apple.WebKit.Networking", WKB_ROLE_NETWORKING},
    {".GPU", "GPUExtension.appex", "com.apple.WebKit.GPU", WKB_ROLE_GPU},
};
#define WKB_NHELPERS (sizeof wkb_helpers / sizeof wkb_helpers[0])

/* The table entry for BUNDLE (first suffix match), or NULL. */
static inline const struct wkb_helper *wkb_helper_for(const char *bundle) {
    size_t n = bundle ? strlen(bundle) : 0;
    for (size_t i = 0; i < WKB_NHELPERS; i++) {
        size_t k = strlen(wkb_helpers[i].suffix);
        if (n > k && !strcmp(bundle + n - k, wkb_helpers[i].suffix)) return &wkb_helpers[i];
    }
    return NULL;
}

#define WKB_WEBGL_PATH 1024
#define WKB_WEBGL_RECEIPT_MAX 4096
#define WKB_WEBGL_LAYER "/libFrostlineIndiumMetal.dylib"
#define WKB_WEBGL_HOST "/Volumes/SystemRoot"
struct wkb_webgl { char layer[WKB_WEBGL_PATH], vulkan[WKB_WEBGL_PATH], msl[WKB_WEBGL_PATH]; };
static const char *const wkb_webgl_vulkan_files[] = {"libvulkan.so.1", "libvulkan_lvp.so", "lvp_icd.json"};

/* An absolute path with no "." or ".." component, no empty component and no control character. */
static inline int wkb_webgl_clean_path(const char *v, size_t n) {
    if (n < 2 || n >= WKB_WEBGL_PATH || v[0] != '/' || v[n - 1] == '/') return 0;
    for (size_t i = 0; i < n; i++) {
        if ((unsigned char)v[i] < 0x20 || v[i] == 0x7f) return 0;
        if (v[i] == '/') {
            size_t j = i + 1; while (j < n && v[j] != '/') j++;
            size_t c = j - i - 1;
            if (c == 0 || (c == 1 && v[i + 1] == '.') || (c == 2 && v[i + 1] == '.' && v[i + 2] == '.')) return 0;
        }
    }
    return 1;
}

/* Parse a receipt (TEXT, N bytes) into OUT. Returns NULL, or why it is refused. */
static inline const char *wkb_webgl_parse(const char *text, size_t n, struct wkb_webgl *out) {
    static const char head[] = "frostline-webgl/1\n";
    memset(out, 0, sizeof *out);
    if (n > WKB_WEBGL_RECEIPT_MAX || n < sizeof head - 1 || memcmp(text, head, sizeof head - 1)) return "not a frostline-webgl/1 receipt";
    if (text[n - 1] != '\n' || memchr(text, 0, n)) return "receipt is not complete text";
    const char *p = text + sizeof head - 1, *end = text + n;
    while (p < end) {
        const char *eol = (const char *)memchr(p, '\n', (size_t)(end - p)), *eq = (const char *)memchr(p, '=', (size_t)(eol - p));
        if (!eq) return "receipt line without '='";
        size_t k = (size_t)(eq - p), vn = (size_t)(eol - eq - 1);
        char *dst = k == 5 && !memcmp(p, "layer", 5) ? out->layer : k == 10 && !memcmp(p, "vulkan_dir", 10) ? out->vulkan
                  : k == 9 && !memcmp(p, "msl_cache", 9) ? out->msl : NULL;
        if (!dst) return "unknown receipt key";
        if (dst[0]) return "repeated receipt key";
        if (!wkb_webgl_clean_path(eq + 1, vn)) return "receipt path not absolute and clean";
        memcpy(dst, eq + 1, vn); dst[vn] = 0;
        p = eol + 1;
    }
    size_t ln = strlen(out->layer), hn = strlen(WKB_WEBGL_HOST), sn = strlen(WKB_WEBGL_LAYER);
    if (!ln || !out->vulkan[0]) return "receipt lacks layer or vulkan_dir";
    if (ln <= hn + sn || memcmp(out->layer, WKB_WEBGL_HOST "/", hn + 1) || strcmp(out->layer + ln - sn, WKB_WEBGL_LAYER))
        return "layer is not a host path to libFrostlineIndiumMetal.dylib";
    if (strlen(out->vulkan) + hn + 24 >= WKB_WEBGL_PATH) return "vulkan_dir too long";
    return NULL;
}

/* The Linux calls the loader makes, on host paths. webkit_bridge.m makes them raw (Darling's own calls report euid 0 and take
 * Darwin flags); the host tests make them through libc. Each returns >= 0 or -errno. Every open is O_NOFOLLOW|O_CLOEXEC except
 * WKB_OPEN_REWRITE, which reopens /proc/self/fd/<n> (a magic link) for writing. */
struct wkb_statx {   /* Linux struct statx: the fields used here; the kernel fills 256 bytes */
    unsigned int mask, blksize; unsigned long long attributes; unsigned int nlink, uid, gid; unsigned short mode, pad0;
    unsigned long long ino, size, blocks, attributes_mask; unsigned char rest[192];
};
enum wkb_open { WKB_OPEN_DIR = 1 /* O_PATH|O_DIRECTORY */, WKB_OPEN_READ /* O_RDONLY|O_NONBLOCK */, WKB_OPEN_REWRITE /* O_WRONLY|O_NONBLOCK */ };
struct wkb_sys {
    long (*open_at)(long dirfd, const char *name, enum wkb_open how);
    long (*stat_fd)(long fd, struct wkb_statx *st);
    long (*read_fd)(long fd, void *buf, unsigned long n);
    void (*close_fd)(long fd);
    unsigned int uid;         /* this process's host uid (the launch user's: the guest's too) */
    unsigned int kit_owner;   /* the owner the kit's files may have besides root: 0 in the bridge (root only), the tests' own uid */
};
#define WKB_AT_FDCWD (-100)
#define WKB_EACCES 13

/* The directory holding PATH's last component (a clean host path), opened through a chain of pinned O_PATH|O_NOFOLLOW
 * descriptors from "/": no component may be a link, and every directory must be owned by root or OWNER and writable by
 * nobody else (a root-owned sticky directory such as /tmp is allowed: others cannot rename an entry they do not own; the
 * next component is checked the same way). Returns the descriptor and sets *LEAF, or -1. */
static inline long wkb_webgl_dir(const struct wkb_sys *s, const char *path, unsigned int owner, const char **leaf) {
    long fd = s->open_at(WKB_AT_FDCWD, "/", WKB_OPEN_DIR);
    const char *p = path + 1;
    for (;;) {
        struct wkb_statx st;
        if (fd < 0) return -1;
        if (s->stat_fd(fd, &st) || !S_ISDIR(st.mode) || (st.uid != 0 && st.uid != owner)
            || ((st.mode & 022) && !(st.uid == 0 && (st.mode & S_ISVTX)))) { s->close_fd(fd); return -1; }
        const char *slash = strchr(p, '/');
        if (!slash) { *leaf = p; return fd; }
        char name[256]; size_t n = (size_t)(slash - p);
        if (n >= sizeof name) { s->close_fd(fd); return -1; }
        memcpy(name, p, n); name[n] = 0;
        long next = s->open_at(fd, name, WKB_OPEN_DIR);
        s->close_fd(fd);
        fd = next; p = slash + 1;
    }
}

/* A kit file: PATH (a host path) is a regular file owned by root (or the kit owner) that nobody else may write, under a
 * directory chain only they can change (wkb_webgl_dir). The launch user, and so the guest, can neither rewrite it nor replace
 * it or any directory above it, so the path names these bytes when the GPU helper loads it later. */
static inline int wkb_webgl_kit_file(const struct wkb_sys *s, const char *path) {
    const char *leaf; long dir = wkb_webgl_dir(s, path, s->kit_owner, &leaf);
    if (dir < 0) return 0;
    long fd = s->open_at(dir, leaf, WKB_OPEN_READ);
    s->close_fd(dir);
    if (fd < 0) return 0;
    struct wkb_statx st;
    int ok = !s->stat_fd(fd, &st) && S_ISREG(st.mode) && (st.uid == 0 || st.uid == s->kit_owner) && !(st.mode & 022);
    s->close_fd(fd);
    return ok;
}

/* A control file (the receipt; a dev overlay's layer copy): the runner wrote it into this run's control folder, mode 0600,
 * one link, owned by this uid, under a chain of directories owned by root or this uid that nobody else may write. The guest
 * runs as the same uid, so ownership proves nothing about it. What does: this process may not open the file for writing
 * although its mode allows that, so the refusal (EACCES) comes from the launch's Landlock domain (source_guard.py). Every
 * root that domain grants carries WRITE_FILE with the MAKE, REMOVE and REFER rights, so a file it refuses to open for writing
 * lies under no root: nothing above it can be renamed or replaced from the guest either. The probe reopens the very file
 * read here (/proc/self/fd), never the name again. Returns a read descriptor (O_NONBLOCK: a FIFO is never waited on, and is
 * refused as not regular), or -1. */
static inline long wkb_webgl_control_file(const struct wkb_sys *s, const char *path) {
    const char *leaf; long dir = wkb_webgl_dir(s, path, s->uid, &leaf);
    if (dir < 0) return -1;
    long fd = s->open_at(dir, leaf, WKB_OPEN_READ);
    s->close_fd(dir);
    if (fd < 0) return -1;
    struct wkb_statx st; char self[64];
    if (s->stat_fd(fd, &st) || !S_ISREG(st.mode) || st.uid != s->uid || (st.mode & 07777) != 0600 || st.nlink != 1) { s->close_fd(fd); return -1; }
    snprintf(self, sizeof self, "/proc/self/fd/%ld", fd);
    long w = s->open_at(WKB_AT_FDCWD, self, WKB_OPEN_REWRITE);
    if (w >= 0) s->close_fd(w);
    if (w != -WKB_EACCES) { s->close_fd(fd); return -1; }
    return fd;
}

/* Read and check the receipt at RECEIPT (its /Volumes/SystemRoot form) into OUT. Returns NULL (WebGL on), or why it is off.
 * The receipt is a control file. The layer is a kit file, or a control file in the receipt's own folder (a dev overlay's
 * copy); the Vulkan files are kit files. */
static inline const char *wkb_webgl_load(const struct wkb_sys *s, const char *receipt, struct wkb_webgl *out) {
    memset(out, 0, sizeof *out);
    size_t hn = strlen(WKB_WEBGL_HOST);
    if (!receipt || strncmp(receipt, WKB_WEBGL_HOST "/", hn + 1) || !wkb_webgl_clean_path(receipt + hn, strlen(receipt + hn)))
        return "receipt is not a clean host path";
    const char *rpath = receipt + hn;
    long fd = wkb_webgl_control_file(s, rpath);
    if (fd < 0) return "receipt is not a runner-written file outside every guest write root";
    char buf[WKB_WEBGL_RECEIPT_MAX + 1]; size_t n = 0; long r;
    while (n < sizeof buf && (r = s->read_fd(fd, buf + n, sizeof buf - n)) > 0) n += (size_t)r;
    s->close_fd(fd);
    const char *why = wkb_webgl_parse(buf, n, out);
    if (why) return why;
    const char *layer = out->layer + hn, *slash = strrchr(rpath, '/');
    size_t rd = (size_t)(slash - rpath);
    if (!wkb_webgl_kit_file(s, layer)) {
        if (strncmp(layer, rpath, rd + 1) || strchr(layer + rd + 1, '/')) return "layer is not the kit's root-owned file";
        long lfd = wkb_webgl_control_file(s, layer);
        if (lfd < 0) return "overlay layer is not a runner-written file outside every guest write root";
        s->close_fd(lfd);
    }
    char path[WKB_WEBGL_PATH + 64];
    for (size_t i = 0; i < sizeof wkb_webgl_vulkan_files / sizeof wkb_webgl_vulkan_files[0]; i++) {
        snprintf(path, sizeof path, "%s/%s", out->vulkan, wkb_webgl_vulkan_files[i]);
        if (!wkb_webgl_kit_file(s, path)) return "a Vulkan file is not the kit's root-owned file";
    }
    return NULL;
}

/* Drop every FROSTLINE_WK_WEBGL* variable from this process's environment (ENVP is environ; the receipt path is copied
 * first). Returns how many were dropped. */
static inline int wkb_webgl_scrub(char **envp) {
    int dropped = 0;
    for (char **e = envp; *e; ) {
        if (!strncmp(*e, "FROSTLINE_WK_WEBGL", 18)) {
            char k[64]; size_t n = strcspn(*e, "=");
            snprintf(k, sizeof k, "%.*s", (int)n, *e);
            unsetenv(k); dropped++;   /* unsetenv shifts the entries down: look at *e again */
        } else e++;
    }
    return dropped;
}

/* A helper's DYLD_INSERT_LIBRARIES into OUT (CAP bytes): this bridge (SELF), then the runner's own guard libraries from the
 * app's list (INSERTS) by exact path, then, for the GPU helper with WebGL on (WEBGL), the layer and nothing else from the
 * app. Returns 0, or -1 when it does not fit. */
static const char *const wkb_carried[] = {"/usr/lib/libFrostlineTLS19.dylib", "/bin/LinuxAXLookupCache.dylib"};   /* run.py's paths */
static inline int wkb_helper_inserts(const char *self, const char *inserts, const struct wkb_webgl *w, int webgl, char *out, size_t cap) {
    size_t n = (size_t)snprintf(out, cap, "%s", self);
    if (n >= cap) return -1;
    if (webgl) {
        n += (size_t)snprintf(out + n, cap - n, ":%s", w->layer);
        return n < cap ? 0 : -1;
    }
    for (const char *p = inserts ? inserts : ""; *p; ) {
        size_t k = strcspn(p, ":");
        for (size_t i = 0; i < sizeof wkb_carried / sizeof wkb_carried[0]; i++)
            if (k == strlen(wkb_carried[i]) && !memcmp(p, wkb_carried[i], k)) {
                n += (size_t)snprintf(out + n, cap - n, ":%s", wkb_carried[i]);
                if (n >= cap) return -1;
            }
        p += k + (p[k] == ':');
    }
    return 0;
}

/* The settings of the GPU helper that loads the layer: "KEY=VALUE" into OUT, returns how many. The helper inherits no other
 * FROSTLINE_INDIUM_ variable (wkb_webgl_inherited). */
#define WKB_WEBGL_MAX 3
#define WKB_WEBGL_LEN (WKB_WEBGL_PATH + 32)
static inline int wkb_webgl_helper_env(const struct wkb_webgl *w, char out[WKB_WEBGL_MAX][WKB_WEBGL_LEN]) {
    int n = 0;
    snprintf(out[n++], WKB_WEBGL_LEN, "FROSTLINE_INDIUM_WEBGL=gpu-helper");
    snprintf(out[n++], WKB_WEBGL_LEN, "FROSTLINE_INDIUM_VULKAN_DIR=%s", w->vulkan);
    if (w->msl[0]) snprintf(out[n++], WKB_WEBGL_LEN, "FROSTLINE_INDIUM_MSL_CACHE=%s", w->msl);
    return n;
}

/* Whether an inherited environment entry is an Indium setting (dropped from the GPU helper that loads the layer). */
static inline int wkb_webgl_inherited(const char *entry) { return !strncmp(entry, "FROSTLINE_INDIUM_", 17); }
#endif
