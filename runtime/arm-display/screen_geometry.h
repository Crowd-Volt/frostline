/* frostline canon4.2: logical points and render scale of the one owned display. Every site that needs the screen size
 * (DisplayHost, the FrontBoard host scene, the provider lease check, the IOHID touch injector, the AX system-wide element,
 * the screenshot cache, the SpringBoard stand-in alerts, the probe, the glass bench) reads this header.
 * device-sizes step 1 (2026-11-20): the size is the device profile's, not a constant. run.py --device-profile exports
 * FROSTLINE_SCREEN_PT="W,H" (points, portrait) and FROSTLINE_SCREEN_SAFE="top,bottom" (the profile's portrait safe area,
 * points) into the device environment, which every process of the device inherits (spawn_env.h copies DisplayHost's
 * environment). Unset = the iPhone 17 class screen, 402 x 874 pt with safe area 62/34, exactly as before. A malformed value
 * makes the getters answer 0: DisplayHost refuses to start (display.c screen_geometry_init), so no device runs on it.
 * The framebuffer is rendered at 1x (1 px = 1 pt); apps can be told 2x or 3x (fl_screen_app_scale, below).
 * Profiles: canon/stack/devices/<id>.json. */
#ifndef FROSTLINE_SCREEN_GEOMETRY_H
#define FROSTLINE_SCREEN_GEOMETRY_H
#include <stdint.h>
#include <stdlib.h>
/* Strict "A,B" parser: two decimal numbers (digits, at most one '.' each, no sign, no spaces). 1 = parsed. */
static inline int fl__screen_pair(const char *e, double *a, double *b) {
    double v[2] = {0, 0}; int k = 0, digits = 0, dot = 0; double frac = 0;
    if (!e || !*e) return 0;
    for (const char *c = e;; c++) {
        if (*c >= '0' && *c <= '9') {
            if (digits >= 6) return 0;
            if (dot) { frac /= 10; v[k] += (*c - '0') * frac; } else v[k] = v[k] * 10 + (*c - '0');
            digits++;
        } else if (*c == '.' && !dot && digits) { dot = 1; frac = 1; }
        else if ((*c == ',' && k == 0) || (!*c && k == 1)) {
            if (!digits || (dot && frac == 1)) return 0;
            if (!*c) break;
            k = 1; digits = 0; dot = 0; frac = 0;
        } else return 0;
    }
    *a = v[0]; *b = v[1]; return 1;
}
/* The screen the phone starts with, in points: w then h. Defaults 402 x 874; malformed or out of range (whole points, 200 <= w, h <= 1400;
 * w < h but on a phone with two screens, whose larger one stands on its side when it is opened like a book) = 0 x 0. */
static inline void fl__screen_size(int *w, int *h) {
    static int cw = -1, ch = -1;   /* -1 = not read yet; the value never changes within a process */
    if (cw < 0) {
        const char *e = getenv("FROSTLINE_SCREEN_PT"); double a = 402, b = 874; int ok = 1;
        if (e && *e) ok = fl__screen_pair(e, &a, &b) && a == (int)a && b == (int)b && a >= 200 && b >= 200 && a <= 1400 && b <= 1400 &&
            (a < b || getenv("FROSTLINE_SCREENS"));
        ch = ok ? (int)b : 0; cw = ok ? (int)a : 0;
    }
    *w = cw; *h = ch;
}
/* A phone with two screens (the iPhone Duo): FROSTLINE_SCREENS holds one row a screen, rows with ';' between, in points, as the glass
 * lies in the phone: "ID:W,H,UPRIGHT,BAR,SIDE_BAR,TL,BL,BR,TR,CX,CY,CW,CH,STRIP_W,STRIP_H,BOTTOM" + four sizes "W,H" + "HOLE,COMPACT,REGULAR".
 * UPRIGHT is the app's UIInterfaceOrientation while the phone is held upright (1, or 4 for a glass that lies on its side there); BAR and
 * SIDE_BAR the height of a status bar across the top (upright, on the side); TL to TR the corner radii; C* the camera (all 0: none);
 * STRIP_W and STRIP_H what the clock takes when it stands in a column at the side, or lies across; BOTTOM the home bar's inset; the four
 * sizes are the clock's own corner (column upright, column on its side, across upright, across on its side); HOLE 1: the camera stands in
 * that strip, so the strip stays at one corner of the glass and is kept when an app hides the clock; an app is horizontally compact up to
 * COMPACT points (0: always) and vertically regular from REGULAR. run.py sets it for such a device profile only; unset, as on every other
 * phone, there is one screen, nothing below looks at anything, and FL_SCREEN_* and FL_FRAMEBUFFER_* are the same two constants.
 * The phone has ONE framebuffer, as large as the larger side of either screen, and the screen that is lit lies at its origin: a point of
 * the screen is a point of the framebuffer. Which one is lit changes while an app runs (`device posture`). What leaves DisplayHost is
 * the lit screen's picture alone: its rows one after the other in display.rgba, a file of just that length, its size in display.present. */
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
enum { FL_SCREEN_ROW_NUMBERS = 28 };
typedef struct { int id, w, h, upright; double bar, side_bar, radius[4], camera[4], strip_w, strip_h, bottom, clock[2][2][2]; int hole; double compact, regular; } fl_screen_row;
enum { FL_SCREENS_MAX = 2 };
/* The rows, 0 when there is one screen. A malformed value is no row at all: fl_screen_geometry_valid says so and DisplayHost does not start. */
static inline int fl_screens(const fl_screen_row **rows) {
    static fl_screen_row row[FL_SCREENS_MAX];
    static int count = -1;
    if (count < 0) {
        const char *c = getenv("FROSTLINE_SCREENS");
        int n = 0, ok = c && *c;
        while (ok && *c) {
            double v[FL_SCREEN_ROW_NUMBERS]; int k = 0;
            for (; k < FL_SCREEN_ROW_NUMBERS && ok; k++) {
                char *end; v[k] = (*c >= '0' && *c <= '9') ? strtod(c, &end) : -1;
                if (v[k] < 0 || v[k] > 4096) { ok = 0; break; }
                c = end;
                if (k < FL_SCREEN_ROW_NUMBERS - 1) { ok = *c == (k ? ',' : ':'); c++; }
            }
            if (ok && *c == ';') { c++; ok = *c != 0; } else ok = ok && !*c;
            ok = ok && n < FL_SCREENS_MAX && v[0] == (int)v[0] && v[1] == (int)v[1] && v[2] == (int)v[2] &&
                 v[1] >= 200 && v[1] <= 1400 && v[2] >= 200 && v[2] <= 1400;
            for (int i = 4; i < 10; i++) ok = ok && v[i] <= 200;
            for (int i = 14; i < 25; i++) ok = ok && v[i] <= 300;
            ok = ok && (v[3] == 1 || v[3] == 4) && (v[25] == 0 || v[25] == 1);
            if (!ok) break;
            fl_screen_row *r = &row[n++];
            r->id = (int)v[0]; r->w = (int)v[1]; r->h = (int)v[2]; r->upright = (int)v[3]; r->bar = v[4]; r->side_bar = v[5];
            memcpy(r->radius, v + 6, sizeof r->radius); memcpy(r->camera, v + 10, sizeof r->camera);
            r->strip_w = v[14]; r->strip_h = v[15]; r->bottom = v[16]; memcpy(r->clock, v + 17, sizeof r->clock);
            r->hole = (int)v[25]; r->compact = v[26]; r->regular = v[27];
        }
        count = ok && n == FL_SCREENS_MAX ? n : 0;
    }
    if (rows) *rows = row;
    return count;
}
/* The row a size belongs to, NULL for one that is neither screen's. */
static inline const fl_screen_row *fl_screen_of_size(double w, double h) {
    const fl_screen_row *r; int n = fl_screens(&r);
    for (int k = 0; k < n; k++) if (r[k].w == w && r[k].h == h) return &r[k];
    return 0;
}
/* The interface orientation an app has on the screen S while the phone is held as HELD (UIInterfaceOrientation: 1 upright, 2 upside down,
 * 3 and 4 on its side). A glass that lies on its side in the phone is a quarter turn on. */
static inline long fl_interface_on(const fl_screen_row *s, long held) {
    static const long quarter[5] = {0, 4, 3, 1, 2};
    return s && s->upright == 4 && held >= 1 && held <= 4 ? quarter[held] : held;
}
/* Where the clock is on the screen S for an app in orientation O (1 to 4): RECT is its corner {x, y, w, h} in the app's own points and SAFE
 * the app's safe area {top, left, bottom, right}. ACROSS: it lies across the top, not in a column at the side. HIDDEN: the app shows no
 * clock (RECT is then the camera's corner, empty without one). At a hole the strip stays where the glass has it: top right with the phone
 * upright, bottom left, top left, bottom right as it turns. Without one it is always at the right, or across the top where the app is
 * higher than wide. */
static inline void fl_screen_clock(const fl_screen_row *s, long o, int across, int hidden, double rect[4], double safe[4]) {
    double w = o >= 3 ? s->h : s->w, h = o >= 3 ? s->w : s->h;
    int left = s->hole && (o == 2 || o == 3), low = s->hole && (o == 2 || o == 4), none = hidden && !s->hole;
    const double *size;
    if (!s->hole && o < 3) across = 1;
    size = s->clock[across != 0][s->hole ? o != 1 || hidden : o >= 3];
    rect[2] = none ? 0 : size[0]; rect[3] = none ? 0 : size[1];
    rect[0] = none || left ? 0 : w - rect[2]; rect[1] = none || !low ? 0 : h - rect[3];
    safe[0] = across && !low && !none ? s->strip_h : 0;
    safe[1] = !across && left && !none ? s->strip_w : 0;
    safe[2] = across && low && !none && s->strip_h > s->bottom ? s->strip_h : s->bottom;
    safe[3] = !across && !left && !none ? s->strip_w : 0;
}
/* The middle of the phone's own question (a permission, a system alert) on the screen S, across the app in orientation O, as Apple's puts it
 * (MEASURED, 27.2): on the screen with the hole between the side's edge and the clock's column (191 of 466), on the other in the middle
 * of it all (475.5 of 951), and half open on the page to the right of the fold (711.25: from 20 pt after the fold to 24 before the edge).
 * Turned otherwise it is not measured: the same rules, and an app higher than wide keeps the middle. */
static inline double fl_question_middle(const fl_screen_row *s, long o, int half) {
    double at[4], safe[4], w = o >= 3 ? s->h : s->w;
    fl_screen_clock(s, o, 0, 0, at, safe);
    return s->hole ? (safe[1] + w - safe[3]) / 2 : half && o >= 3 ? (w / 2 + 20 + w - 24) / 2 : w / 2;
}
/* RECT, in the points of an app in orientation O on the screen S, in the points of the glass (fl_scene_to_display, for a rectangle) */
static inline void fl_rect_on_glass(const fl_screen_row *s, long o, double r[4]) {
    double x = r[0], y = r[1], w = r[2], h = r[3];
    switch (o) {
    case 2: r[0] = s->w - x - w; r[1] = s->h - y - h; break;
    case 3: r[0] = s->w - y - h; r[1] = x; r[2] = h; r[3] = w; break;
    case 4: r[0] = y; r[1] = s->h - x - w; r[2] = h; r[3] = w; break;
    default: break;
    }
}
/* How such a phone is folded, one line in /frames/posture: the runner writes it before the phone starts and `device posture` while it runs.
 *   seq=<n> posture=<closed|half|open> screen=<row's id> hinge=<status 0..3>,<radians> [motion=1 ]regions=<the fold's scene regions, may be empty>
 * motion: somebody is to see it fold (fold_motion.h); without it the phone shows the end at once.
 * 1: OUT holds it. 0: not such a line, or a screen the phone does not have. */
typedef struct { unsigned long long seq; const fl_screen_row *screen; int status, motion; double angle; char regions[512]; } fl_posture;
static inline int fl_posture_parse(const char *line, fl_posture *out) {
    const fl_screen_row *r; int n = fl_screens(&r), id = -1, at = 0, k = 0;
    memset(out, 0, sizeof *out);
    if (sscanf(line, "seq=%llu posture=%*15[a-z] screen=%d hinge=%d,%lf %n", &out->seq, &id, &out->status, &out->angle, &at) != 4 || !at) return 0;
    if (!strncmp(line + at, "motion=1 ", 9)) { out->motion = 1; at += 9; }
    if (strncmp(line + at, "regions=", 8)) return 0;
    at += 8;
    while (k < n && r[k].id != id) k++;
    size_t len = strcspn(line + at, "\r\n");
    if (k == n || out->status < 0 || out->status > 3 || !(out->angle >= 0 && out->angle <= 6.2832) || len >= sizeof out->regions) return 0;
    out->screen = &r[k]; memcpy(out->regions, line + at, len);
    return 1;
}
/* The posture in FD's file, read once; FD is closed. 0: OUT is empty, or what an unwhole line said before it broke off. */
static inline int fl_posture_read(int fd, fl_posture *out) {
    memset(out, 0, sizeof *out);
    char line[768] = {0}; ssize_t n = fd < 0 ? -1 : read(fd, line, sizeof line - 1);
    if (fd >= 0) close(fd);
    return n > 0 && fl_posture_parse(line, out);
}
#define FL_POSTURE_FILE "/frames/posture"
#define FL_POSTURE_OPEN (O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK)
/* 1 when a file of SIZE bytes holds the picture of one of two screens (4 bytes a point); 0 on every phone with one. */
static inline int fl_picture_of_screen(long long size) {
    const fl_screen_row *r; int n = fl_screens(&r);
    for (int k = 0; k < n; k++) if (size == (long long)r[k].w * r[k].h * 4) return 1;
    return 0;
}
/* The lit screen of a phone with two, as its width << 32 | height; 0 = the one it was started with. In DisplayHost the compositor writes
 * it with the first picture of the other screen (genuine_ca_output.m). A process of its own that asks for the size defines
 * FL_SCREEN_OUTSIDE before it includes this header and gets it from the record beside the picture (display.present, width and height at
 * byte 48), at each question. */
__attribute__((weak, visibility("hidden"))) _Atomic uint64_t fl_lit_screen = 0;
static inline void fl_screen_light(int w, int h) { fl_lit_screen = (uint64_t)(uint32_t)w << 32 | (uint32_t)h; }
static inline void fl__screen_lit(int *w, int *h) {
    if (fl_screens(0)) {
        uint64_t lit = fl_lit_screen;
#ifdef FL_SCREEN_OUTSIDE
        uint32_t said[14] = {0}; int fd = open("/frames/display.present", O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
        if (fd >= 0) { if (pread(fd, said, sizeof said, 0) == (ssize_t)sizeof said && said[0] == 0x52504c46u &&
                           fl_screen_of_size(said[12], said[13])) lit = (uint64_t)said[12] << 32 | said[13];
                       close(fd); }
#endif
        if (lit) { *w = (int)(lit >> 32); *h = (int)(uint32_t)lit; return; }
    }
    fl__screen_size(w, h);
}
static inline int fl_screen_pt_w(void) { int w, h; fl__screen_lit(&w, &h); return w; }
static inline int fl_screen_pt_h(void) { int w, h; fl__screen_lit(&w, &h); return h; }
static inline void fl__framebuffer_size(int *w, int *h) {
    const fl_screen_row *r; int n = fl_screens(&r);
    fl__screen_size(w, h);
    for (int k = 0; k < n && *w; k++) { if (r[k].w > *w) *w = r[k].w; if (r[k].h > *h) *h = r[k].h; }
}
static inline int fl_framebuffer_w(void) { int w, h; fl__framebuffer_size(&w, &h); return w; }
static inline int fl_framebuffer_h(void) { int w, h; fl__framebuffer_size(&w, &h); return h; }
/* The profile's portrait safe area in points (top, bottom). Defaults 62/34; malformed = 0/0 (only the opt-in scene
 * safe-area fallback and the system alert platter read it; DisplayHost refuses a malformed value at start). */
static inline void fl__screen_safe(double *t, double *b) {
    static double ct = -1, cb = -1;
    if (ct < 0) {
        const char *e = getenv("FROSTLINE_SCREEN_SAFE"); double x = 62, y = 34; int ok = 1;
        if (e && *e) ok = fl__screen_pair(e, &x, &y) && x <= 200 && y <= 200;
        cb = ok ? y : 0; ct = ok ? x : 0;
    }
    *t = ct; *b = cb;
}
static inline void fl__lit_safe(double *t, double *b) {
    if (fl_screens(0) && fl_lit_screen) {
        const fl_screen_row *r = fl_screen_of_size(fl_screen_pt_w(), fl_screen_pt_h());
        if (r) { double at[4], safe[4]; fl_screen_clock(r, 1, 0, 0, at, safe); *t = safe[0]; *b = safe[2]; return; }
    }
    fl__screen_safe(t, b);
}
static inline double fl_safe_top(void) { double t, b; fl__lit_safe(&t, &b); return t; }
static inline double fl_safe_bottom(void) { double t, b; fl__lit_safe(&t, &b); return b; }
/* 1 when FROSTLINE_SCREEN_PT, FROSTLINE_SCREEN_SAFE and FROSTLINE_SCREENS (if set) are well formed and the phone starts on one of its screens. */
static inline int fl_screen_geometry_valid(void) {
    double t, b; fl__screen_safe(&t, &b);
    const char *s = getenv("FROSTLINE_SCREEN_SAFE"), *two = getenv("FROSTLINE_SCREENS");
    int w, h; fl__screen_size(&w, &h);
    return w > 0 && (!(s && *s) || t > 0 || b > 0) && (!(two && *two) || fl_screen_of_size(w, h));
}
/* 1 on an iPad (FROSTLINE_SCREEN_IDIOM=pad, run.py from the device profile). Unset = a phone. An iPad has no sensor housing, keeps its
 * top inset in every orientation and lets an app stand upside down. */
static inline int fl_screen_is_pad(void) {
    const char *e = getenv("FROSTLINE_SCREEN_IDIOM");
    return e && e[0] == 'p' && e[1] == 'a' && e[2] == 'd' && !e[3];
}
/* May the scene stand upside down? An iPhone's only when the app started so (LAUNCH, UIInterfaceOrientation), an iPad's always. */
static inline int fl_upside_down(long launch) { return launch == 2 || fl_screen_is_pad(); }
/* The safe area of a scene on its side, as the struct TYPE {top, left, bottom, right}: an iPhone's housing and corners take TOP from both
 * ends, an iPad keeps its status bar at the top. */
#define FL_SIDE_INSETS(TYPE, TOP, BOTTOM) (fl_screen_is_pad() ? (TYPE){(TOP), 0, (BOTTOM), 0} : (TYPE){0, (TOP), (BOTTOM), (TOP)})
/* FL_SCREEN_*: the screen a person looks at (touches, pictures, the accessibility tree, a system alert). FL_FRAMEBUFFER_*: what DisplayHost
 * owns and draws into (the display's mode, the lease, the render buffer). One and the same on a phone of one screen. */
#define FL_SCREEN_PT_W (fl_screen_pt_w())
#define FL_SCREEN_PT_H (fl_screen_pt_h())
#ifndef FL_SCREEN_SCALE
#define FL_SCREEN_SCALE 1
#endif
#define FL_SCREEN_PX_W (FL_SCREEN_PT_W * FL_SCREEN_SCALE)
#define FL_SCREEN_PX_H (FL_SCREEN_PT_H * FL_SCREEN_SCALE)
#define FL_FRAMEBUFFER_W (fl_framebuffer_w() * FL_SCREEN_SCALE)
#define FL_FRAMEBUFFER_H (fl_framebuffer_h() * FL_SCREEN_SCALE)
#define FL_FRAMEBUFFER_ROW_BYTES (FL_FRAMEBUFFER_W * 4)
#define FL_FRAMEBUFFER_BYTES (FL_FRAMEBUFFER_ROW_BYTES * FL_FRAMEBUFFER_H)
/* CA display mode bits (ca_display_info.h ca_display_info_mode: 14-bit width, 14-bit height, 60 Hz 16.16 at bit 29,
 * color code 1 and encoding 1): 320x640 = 0x1087800000a00140, 402x874 = 0x1087800000da8192. */
#define FL_SCREEN_CA_MODE (UINT64_C(0x1087800000000000) | (uint64_t)FL_FRAMEBUFFER_W | ((uint64_t)FL_FRAMEBUFFER_H << 14))
/* The portrait safe area in points: the profile's (iPhone 17 default 62/34, MEASURED in the Mac reference layer dump:
 * header at y 62, UITabBar 83 = 49 + 34; device-sizes step 0 Mac probe per size). Read by the system alert platter. */
#define FL_SAFE_TOP (fl_safe_top())
#define FL_SAFE_BOTTOM (fl_safe_bottom())
#if FL_SCREEN_SCALE != 1
#error "FL_SCREEN_SCALE is the framebuffer's scale and stays 1; the scale apps see is fl_screen_app_scale() below"
#endif
/* lab 3 v126 (screen scale phase 2): the scale APPS are told, 1..3 (LINUX_DISPLAY_SCREEN_SCALE, set by run.py --screen-scale;
 * unset = 1). With N > 1 the genuine CA virtual display is WN x HN px (402N x 874N on the default), so every app-side producer agrees: CADisplay's mode
 * (pixel size), MobileGestalt main-screen-width/height/scale (SIMULATOR_MAINSCREEN_*, read by -[CADisplayMode preferredScale]
 * for the main display: QuartzCore 23F77 0x17000, MEASURED by disassembly), FBSDisplayConfiguration (pixelSize 402N x 874N,
 * scale N, bounds 402 x 874 pt) and UIScreen. UIKit then draws backing stores at N. Everything DisplayHost owns stays in points
 * at 1x: its hosted root, the render buffer, the framebuffer, present records, recordings, screenshots, the touch injector and
 * the ui-tree; QuartzCore's composite samples the Nx backing stores down into the 1x framebuffer (lab 3 v125 cost table:
 * REPORT-v125-screen-scale.md). Returns 0 for a malformed value (callers refuse to start). */
static inline unsigned fl_screen_app_scale(void) {
    static unsigned cached;   /* 0 = not read yet; 0xffffffff = malformed */
    if (!cached) {
        const char *e = getenv("LINUX_DISPLAY_SCREEN_SCALE");
        unsigned v = 1;
        if (e && *e) v = (e[0] >= '1' && e[0] <= '3' && !e[1]) ? (unsigned)(e[0] - '0') : 0;
        cached = v ? v : 0xffffffffu;
    }
    return cached == 0xffffffffu ? 0 : cached;
}
/* #2612: the interface orientation a device orientation gives an app that supports it. UIKit pairs them by value:
 * UIDeviceOrientationLandscapeLeft (3, home side right) = UIInterfaceOrientationLandscapeRight (3, scene top at the display's
 * right), and 4 = 4; portrait 1 and upside down 2 likewise. FaceUp/FaceDown (5, 6) and unknown: 0 (the interface stays).
 * MEASURED 12-11 (the Mac simulator, ParityLab multitouch canvas): XCTest's display-space pinch rect after
 * XCUIDevice.orientation = .landscapeLeft is {{99.33, 297}, {252, 280}}, the canvas at the display's right half, which is
 * fl_scene_to_display(3, ...). Frostline mapped device 3 to interface 4 and turned every landscape run 180 degrees. */
static inline long fl_interface_for_device(long device) {
    return device >= 1 && device <= 4 ? device : 0;
}
/* Wave 3 P0 (geo-safe-area-live, #1204): rotated-scene points. UIKit interface orientation: 1 portrait, 2 upside down,
 * 3 landscape right (scene top at the display's right), 4 landscape left. The scene of a rotated app is sw x sh points
 * (874 x 402 in landscape). fl_display_to_scene is the CLI plans' C90 map; fl_scene_to_display its inverse. */
static inline void fl_display_to_scene(long orientation, double *x, double *y) {
    double dx = *x, dy = *y;
    switch (orientation) {
    case 3: *x = dy; *y = FL_SCREEN_PT_W - dx; break;
    case 4: *x = FL_SCREEN_PT_H - dy; *y = dx; break;
    case 2: *x = FL_SCREEN_PT_W - dx; *y = FL_SCREEN_PT_H - dy; break;
    default: break;
    }
}
static inline void fl_scene_to_display(long orientation, double *x, double *y) {
    double sx = *x, sy = *y;
    switch (orientation) {
    case 3: *x = FL_SCREEN_PT_W - sy; *y = sx; break;
    case 4: *x = sy; *y = FL_SCREEN_PT_H - sx; break;
    case 2: *x = FL_SCREEN_PT_W - sx; *y = FL_SCREEN_PT_H - sy; break;
    default: break;
    }
}
/* #2606: a hosted context's point or rect turned between its own (scene) space and the display (to_display) by the orientation
 * the context is drawn at (fl_axctx_orientation): the AX hosted conversions 91503..91506. A rect keeps its two corners, so it
 * stays the same rect on the display (width and height swap for a quarter turn). */
static inline void fl_hosted_turn_rect(long orientation, int to_display, int point, double *x, double *y, double *w, double *h) {
    double x0 = *x, y0 = *y, x1 = *x + (point ? 0 : *w), y1 = *y + (point ? 0 : *h);
    if (to_display) { fl_scene_to_display(orientation, &x0, &y0); fl_scene_to_display(orientation, &x1, &y1); }
    else { fl_display_to_scene(orientation, &x0, &y0); fl_display_to_scene(orientation, &x1, &y1); }
    *x = x0 < x1 ? x0 : x1; *y = y0 < y1 ? y0 : y1;
    if (!point) { *w = x1 > x0 ? x1 - x0 : x0 - x1; *h = y1 > y0 ? y1 - y0 : y0 - y1; }
    else { *x = x0; *y = y0; }
}
/* An XCTest digitizer point (normalized by the PORTRAIT display size) to the display point that is hit-tested and kept for a
 * lift. On a phone with two screens the test daemon measures by the display that DisplayHost owns, as large as both need, also while
 * the smaller one is lit (MEASURED iOS 27.2 24B91016s: a tap at 191,80 of the closed phone's 466x678 came as 0.2855,0.0841, of
 * 669x951); a point beyond the lit screen is refused. #2606: XCTest's points are DISPLAY points in every orientation, as on iOS (the hosted conversions turn each context's
 * frames onto the display, ax_systemwide.m, and XCTest reads the real interface orientation, listener.m); MEASURED 12-11 Mac
 * simulator, ParityLab canvas in landscapeLeft: the pinch rect {{99.33, 297}, {252, 280}} lies in display space. A point outside
 * [0,1] x [0,1] is refused (-1); an edge point is pinned inside the display's half-open bounds [0,W) x [0,H), which is what
 * the hit test covers. */
#define FL_SYNTH_EDGE_INSET (1.0 / 1024.0)
/* The word from the injector to SpringBoard's helper (app-runner/ax_systemwide.m) that a test's finger, which a system alert had, is up. */
#define FL_ALERT_TOUCH_ENDED "org.frostline.system-alert.touch-ended"
static inline int fl_synth_point(double nx, double ny, double *display_x, double *display_y) {
    if (!(nx >= 0 && nx <= 1 && ny >= 0 && ny <= 1)) return -1;   /* NaN fails every comparison; infinite or outside */
    double x = nx * fl_framebuffer_w(), y = ny * fl_framebuffer_h();
    if (x > FL_SCREEN_PT_W + FL_SYNTH_EDGE_INSET || y > FL_SCREEN_PT_H + FL_SYNTH_EDGE_INSET) return -1;
    if (x > FL_SCREEN_PT_W - FL_SYNTH_EDGE_INSET) x = FL_SCREEN_PT_W - FL_SYNTH_EDGE_INSET;
    if (y > FL_SCREEN_PT_H - FL_SYNTH_EDGE_INSET) y = FL_SCREEN_PT_H - FL_SYNTH_EDGE_INSET;
    *display_x = x; *display_y = y;
    return 0;
}
/* The HID edge flags of a touch that starts at the display point (x, y): what a digitizer says of a finger that comes in over the
 * edge. UIKit reads them, not the place: without them UIScreenEdgePanGestureRecognizer fails at the first touch, so an app's own
 * edge swipe never begins and Back by swipe is left to the slower swipe over the content (MEASURED 26.5). The rule is Recap's own
 * for its synthetic touches (-[RCPSyntheticEventStream _isEdgePoint:getMask:], 26.5): the outer hundredth of the portrait display
 * on each side, one flag a side, and 0x40000 with any of them. MEASURED with XCTest: a drag from x = 0 carries 0x8040000. */
static inline uint32_t fl_edge_flags(double x, double y) {
    double nx = x / FL_SCREEN_PT_W, ny = y / FL_SCREEN_PT_H;
    uint32_t f = (nx < 0.01 ? 0x8000000u : 0) | (ny < 0.01 ? 0x2000000u : 0) | (nx > 0.99 ? 0x4000000u : 0) | (ny > 0.99 ? 0x1000000u : 0);
    return f ? f | 0x40000u : 0;
}
/* The flags belong to the touch: decided at its down (phase 0), said again by each of its events, gone after its up (phase 2). */
static inline uint32_t fl_edge_of_touch(uint32_t *kept, int phase, double x, double y) {
    if (phase == 0) *kept = fl_edge_flags(x, y);
    uint32_t f = *kept;
    if (phase == 2) *kept = 0;
    return f;
}
/* The flags of an XCTest touch, from those it came with (SAID): the test daemon looks for the edges of the whole display (fl_synth_point),
 * so on a phone with two screens the lit one's edges take their place. X, Y: the display point. */
static inline uint32_t fl_synth_edges(uint32_t said, uint32_t *kept, int phase, double x, double y) {
    return fl_screens(0) ? (said & ~0xF040000u) | fl_edge_of_touch(kept, phase, x, y) : said;
}
/* #1752: the keyboard window's context (UIWindowLevel 1e7; band, as %g prints it) is hosted on DisplayHost's UNROTATED panel in
 * a rotated composition (UIKit turns the keyboard inside its own window, as SpringBoard's panel does), not inside the rotated
 * scene layer. genuine_ca_output.m hosts by this band; the touch injector delivers by where the context is hosted. */
static inline int fl_panel_hosted_level(double level) {
    return level >= 1e6 && level < 1e8;
}
/* The two choices of an iPhone's status bar in which SpringBoard's own class (SystemStatusUI) differs from the copy in UIKit that
 * status_bar.m uses (READ, 26.5). A screen up to 402 points wide has the medium bar, smaller writing and icons; UIKit's copy says 393,
 * which leaves out the iPhone 17. And the parts stand further out the rounder the screen's corners are and the lower its island
 * lies; UIKit's copy has 17 and 18 for every screen. */
static inline int fl_status_bar_is_medium(double width) { return width > 0 && width <= 402; }
typedef struct { double top, leading, trailing; } fl_status_bar_edges;
static inline fl_status_bar_edges fl_status_bar_insets(double corner, double island_top, double scale) {
    if (!(scale >= 1 && scale <= 4)) scale = 1;
    if (!(corner > 0 && corner < 200)) corner = 55;
    if (!(island_top > 14 && island_top < 120)) island_top = 14;
    double round = __builtin_floor((corner - 55) * scale / 10) / scale, low = __builtin_floor((island_top - 14) * scale / -3) / scale;
    return (fl_status_bar_edges){round, round + low + 17, round + low + 18};
}
/* Whether genuine_ca_output.m hosts a context on the unrotated panel: only in a rotated composition, and only in the keyboard
 * band. The compositor hosts by it and records the same contexts for the touch injector, so drawing and touch delivery cannot
 * disagree. */
static inline int fl_host_on_unrotated_panel(int rotated, double level) {
    return rotated && fl_panel_hosted_level(level);
}
/* Which window an input plan goes to. ASKED is the number the sender kept for the app's window. The app may have another one by now (it
 * was started again, or replaced its window), and an event with a number nobody has is lost without a word while its sender hears
 * "done". IDS are the windows the picture on the screen was made of, LEVELS their UIWindowLevels, the lowest first, and PIDS whose they
 * are (0 = not known, -1 = the window is gone: an app without a window leaves its last picture there).
 * The asked one while it is the app's; else the app's lowest one, which is what a sender looks up; else the asked one while it is on
 * the screen at all or nothing is known (N = 0). 0 = the app has no window there, so nothing can take the input. The app's lowest one is
 * one below the status bar, or, when it has none there, one above it (an app may show only an alert's window). Never one on the status
 * bar's own level, which is ours and lives in the app's process, also when the app has no window left (MEASURED), nor the keyboard's. */
#define FL_STATUS_BAR_LEVEL 1000.0
static inline uint32_t fl_input_window(uint32_t asked, long app, const uint32_t *ids, const int *pids, const double *levels, unsigned n) {
    uint32_t own = 0, above = 0;
    int there = 0;
    for (unsigned k = 0; k < n; ++k) {
        int mine = app > 0 && pids[k] == app;
        if (ids[k] == asked && mine) return asked;
        there |= ids[k] == asked && pids[k] >= 0;
        if (mine && !own && levels[k] < FL_STATUS_BAR_LEVEL) own = ids[k];
        if (mine && !above && levels[k] > FL_STATUS_BAR_LEVEL && !fl_panel_hosted_level(levels[k])) above = ids[k];
    }
    return own ? own : above ? above : there || !n ? asked : 0;
}
/* #2606: the orientation a hosted context is drawn at, for the AX hosted conversions (genuine_ca_output.m, ax_systemwide.m): a
 * context inside the rotated scene layer is turned by the composition's interface orientation; one on the unrotated panel (the
 * keyboard window) and every context of an unrotated composition are not (1). */
static inline int fl_axctx_orientation(int composition_orientation, int on_unrotated_panel) {
    return on_unrotated_panel || composition_orientation < 2 || composition_orientation > 4 ? 1 : composition_orientation;
}
/* #2606: the context id a context-orientation request {x = the context id, y = 0} names (genuine_ca_output.m's AX
 * hit server): an integer 1..UINT32_MAX with y == 0, else 0 (the server answers EINVAL). The range is checked before the cast,
 * so NaN, the infinities and out-of-range values never reach it. */
static inline uint32_t fl_axctx_request_context(double x, double y) {
    if (!(y == 0) || !(x >= 1 && x <= 4294967295.0)) return 0;
    uint32_t context = (uint32_t)x;
    return (double)context == x ? context : 0;
}
/* The orientation the system-wide AX server turns a hosted conversion by (ax_systemwide.m): DisplayHost's answer when the
 * transport worked, it answered for the context asked and the orientation is 1..4; anything else is 1 (the identity). */
static inline int fl_axctx_answer_orientation(int rc, uint32_t asked, uint32_t answered, int orientation) {
    return !rc && answered == asked && orientation >= 1 && orientation <= 4 ? orientation : 1;
}
/* Records into a small shared buffer (listener.m record:, 32 events in all) are rarer still: 1, 10, 100, ... */
static inline int fl_record_due(unsigned long long n) {
    if (!n) return 0;
    while (n % 10 == 0) n /= 10;
    return n == 1;
}
/* Bounded logging for per-request lines (the AX hit server, the orientation observer): the first 64, then 100, 1000, ... */
static inline int fl_log_due(unsigned long long n) {
    if (n <= 64) return 1;
    while (n >= 10 && n % 10 == 0) n /= 10;
    return n == 1;
}
/* Which space a synthesized (XCTest) touch is delivered in: 1 = the rotated scene's interface space, 0 = display points.
 * A context of the rotated scene's own process takes scene points only when it is drawn inside the rotated scene layer; a
 * context hosted on the unrotated panel (the keyboard window, see above) is in display space, like a hosted view service's
 * (another pid). MEASURED 4.38.32 (Moonlight, landscape): the keyboard context got the scene point (163,233), read it as a
 * display point and typed "e" (landscape 233,239); the Mac taps no key there. Unknown scene owner (0): display. */
static inline int fl_synth_in_scene(long orientation, long hit_pid, long scene_pid, int on_unrotated_panel) {
    return orientation != 1 && scene_pid > 0 && hit_pid == scene_pid && !on_unrotated_panel;
}
/* The point a synthesized contact is delivered at, from its display point (fl_synth_point's, pinned): the scene point when the
 * touched context takes scene space (fl_synth_in_scene), else the display point. One contact and every finger of a multi-contact
 * frame (XCUIElement pinch, rotate, two-finger swipe) go through fl_synth_point and this, so a gesture's fingers and a tap at the
 * same place land on the same point. */
static inline void fl_synth_delivered(long orientation, int in_scene, double display_x, double display_y, double *x, double *y) {
    *x = display_x; *y = display_y;
    if (in_scene) fl_display_to_scene(orientation, x, y);
}
#if defined(__OBJC__) && defined(FL_SCREEN_DISPLAY)
#include <objc/message.h>
#include <objc/runtime.h>
/* DISPLAY (an FBSDisplayConfiguration: the one display DisplayHost owns, as large as both screens need) as the screen S alone: the same
 * display in a mode of that screen's size. The first screen of the row is the app's main one and stays so. The other one is a display of its
 * own, main-like and of unknown type, as SpringBoard says the inner screen of the iPhone Duo (MEASURED: "Unknown.main"): UIKit then makes a
 * second UIScreen for it, moves the scene there, and UIScreen.main goes on being the outer one (READ, 24B91016s:
 * -[UIScene _noteDisplayIdentityDidChangeWithConfiguration:]). It keeps the number of the display that DisplayHost has, for QuartzCore.
 * nil when the runtime's classes differ. */
static inline id fl_display_second(id display) {
    Class made = objc_getClass("FBSDisplayConfigurationBuilder");
    SEL init = sel_registerName("initWithConfiguration:"), type = sel_registerName("setDisplayType:"), like = sel_registerName("setUIKitMainLike"),
        name = sel_registerName("setUniqueIdentifier:"), build = sel_registerName("buildConfigurationWithError:");
    static const char *const types[5] = {"@24@0:8@16", "v24@0:8q16", "v16@0:8", "v24@0:8@16", "@24@0:8o^@16"};
    SEL all[5] = {init, type, like, name, build};
    for (int k = 0; k < 5; k++) {
        Method m = made ? class_getInstanceMethod(made, all[k]) : NULL;
        if (!m || strcmp(method_getTypeEncoding(m), types[k])) return nil;
    }
    id builder = ((id (*)(id, SEL, id))objc_msgSend)([made alloc], init, display);
    ((void (*)(id, SEL, long))objc_msgSend)(builder, type, 7);
    ((void (*)(id, SEL))objc_msgSend)(builder, like);
    ((void (*)(id, SEL, id))objc_msgSend)(builder, name, @"primary-1");
    return ((id (*)(id, SEL, id *))objc_msgSend)(builder, build, NULL);
}
static inline id fl_display_of_screen(id display, const fl_screen_row *s) {
    SEL now = sel_registerName("currentMode"), hz = sel_registerName("refreshRate"), sized = sel_registerName("_copyWithOverrideSize:scale:refreshRate:"),
        with = sel_registerName("copyWithOverrideMode:");
    Method a = display && s ? class_getInstanceMethod(object_getClass(display), now) : NULL, b = a ? class_getInstanceMethod(object_getClass(display), with) : NULL;
    if (!a || !b || strcmp(method_getTypeEncoding(a), "@16@0:8") || strcmp(method_getTypeEncoding(b), "@24@0:8@16")) return nil;
    id mode = ((id (*)(id, SEL))objc_msgSend)(display, now);
    Method c = mode ? class_getInstanceMethod(object_getClass(mode), sized) : NULL, d = mode ? class_getInstanceMethod(object_getClass(mode), hz) : NULL;
    if (!c || !d || strcmp(method_getTypeEncoding(c), "@48@0:8{CGSize=dd}16d32d40") || strcmp(method_getTypeEncoding(d), "d16@0:8")) return nil;
    /* both are copies: the caller owns them, which a bare message does not tell the compiler */
    id other = (__bridge_transfer id)((void *(*)(id, SEL, CGSize, double, double))objc_msgSend)(mode, sized, CGSizeMake(s->w, s->h),
        (double)fl_screen_app_scale(), ((double (*)(id, SEL))objc_msgSend)(mode, hz));
    id one = other ? (__bridge_transfer id)((void *(*)(id, SEL, id))objc_msgSend)(display, with, other) : nil;
    const fl_screen_row *rows; fl_screens(&rows);
    return one && s != rows ? fl_display_second(one) : one;
}
#endif
#endif
