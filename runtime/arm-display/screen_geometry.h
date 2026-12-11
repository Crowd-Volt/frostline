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
/* The screen in points: w then h. Defaults 402 x 874; malformed or out of range (whole points, 200 <= w < h <= 1400) = 0 x 0. */
static inline void fl__screen_size(int *w, int *h) {
    static int cw = -1, ch = -1;   /* -1 = not read yet; the value never changes within a process */
    if (cw < 0) {
        const char *e = getenv("FROSTLINE_SCREEN_PT"); double a = 402, b = 874; int ok = 1;
        if (e && *e) ok = fl__screen_pair(e, &a, &b) && a == (int)a && b == (int)b && a >= 200 && a < b && b <= 1400;
        ch = ok ? (int)b : 0; cw = ok ? (int)a : 0;
    }
    *w = cw; *h = ch;
}
static inline int fl_screen_pt_w(void) { int w, h; fl__screen_size(&w, &h); return w; }
static inline int fl_screen_pt_h(void) { int w, h; fl__screen_size(&w, &h); return h; }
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
static inline double fl_safe_top(void) { double t, b; fl__screen_safe(&t, &b); return t; }
static inline double fl_safe_bottom(void) { double t, b; fl__screen_safe(&t, &b); return b; }
/* 1 when FROSTLINE_SCREEN_PT and FROSTLINE_SCREEN_SAFE (if set) are well formed. */
static inline int fl_screen_geometry_valid(void) {
    double t, b; fl__screen_safe(&t, &b);
    const char *s = getenv("FROSTLINE_SCREEN_SAFE");
    return fl_screen_pt_w() > 0 && (!(s && *s) || t > 0 || b > 0);
}
#define FL_SCREEN_PT_W (fl_screen_pt_w())
#define FL_SCREEN_PT_H (fl_screen_pt_h())
#ifndef FL_SCREEN_SCALE
#define FL_SCREEN_SCALE 1
#endif
#define FL_SCREEN_PX_W (FL_SCREEN_PT_W * FL_SCREEN_SCALE)
#define FL_SCREEN_PX_H (FL_SCREEN_PT_H * FL_SCREEN_SCALE)
#define FL_SCREEN_ROW_BYTES (FL_SCREEN_PX_W * 4)
#define FL_SCREEN_BYTES (FL_SCREEN_ROW_BYTES * FL_SCREEN_PX_H)
/* CA display mode bits (ca_display_info.h ca_display_info_mode: 14-bit width, 14-bit height, 60 Hz 16.16 at bit 29,
 * color code 1 and encoding 1): 320x640 = 0x1087800000a00140, 402x874 = 0x1087800000da8192. */
#define FL_SCREEN_CA_MODE (UINT64_C(0x1087800000000000) | (uint64_t)FL_SCREEN_PX_W | ((uint64_t)FL_SCREEN_PX_H << 14))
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
/* An XCTest digitizer point (normalized by the PORTRAIT display size, in the scene's interface space) to a display point for
 * the hit test and the same point in scene space for delivery. The scene point must lie in [0,sw] x [0,sh] (no slack: an
 * out-of-scene point is refused, returns -1). Both results are then pinned inside the display's half-open bounds
 * [0,W) x [0,H) (a scene edge point maps onto the display edge W or H, which no hit test covers), and the scene point is
 * re-derived from the pinned display point, so both name the same place. */
#define FL_SYNTH_EDGE_INSET (1.0 / 1024.0)
static inline int fl_synth_point(long orientation, double nx, double ny, double *display_x, double *display_y,
                                 double *scene_x, double *scene_y) {
    if (orientation < 1 || orientation > 4) orientation = 1;
    double sw = orientation >= 3 ? FL_SCREEN_PT_H : FL_SCREEN_PT_W, sh = orientation >= 3 ? FL_SCREEN_PT_W : FL_SCREEN_PT_H;
    if (!(nx == nx) || !(ny == ny) || nx < 0 || ny < 0) return -1;   /* NaN (fails every comparison) or negative */
    double x = nx * FL_SCREEN_PT_W, y = ny * FL_SCREEN_PT_H;
    if (!(x <= sw) || !(y <= sh)) return -1;                          /* beyond the scene, or infinite */
    fl_scene_to_display(orientation, &x, &y);
    if (x < 0) x = 0;
    if (y < 0) y = 0;
    if (x > FL_SCREEN_PT_W - FL_SYNTH_EDGE_INSET) x = FL_SCREEN_PT_W - FL_SYNTH_EDGE_INSET;
    if (y > FL_SCREEN_PT_H - FL_SYNTH_EDGE_INSET) y = FL_SCREEN_PT_H - FL_SYNTH_EDGE_INSET;
    *display_x = x; *display_y = y;
    fl_display_to_scene(orientation, &x, &y);
    *scene_x = x; *scene_y = y;
    return 0;
}
/* #1752: the keyboard window's context (UIWindowLevel 1e7; band, as %g prints it) is hosted on DisplayHost's UNROTATED panel in
 * a rotated composition (UIKit turns the keyboard inside its own window, as SpringBoard's panel does), not inside the rotated
 * scene layer. genuine_ca_output.m hosts by this band; the touch injector delivers by where the context is hosted. */
static inline int fl_panel_hosted_level(double level) {
    return level >= 1e6 && level < 1e8;
}
/* Whether genuine_ca_output.m hosts a context on the unrotated panel: only in a rotated composition, only in the first (below
 * the system overlay) pass, and only in the keyboard band. The compositor hosts by it and records the same contexts for the
 * touch injector, so drawing and touch delivery cannot disagree. */
static inline int fl_host_on_unrotated_panel(int rotated, int above_overlay_pass, double level) {
    return rotated && !above_overlay_pass && fl_panel_hosted_level(level);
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
 * frame (XCUIElement pinch, rotate, two-finger swipe: parity-ui-g 12-07, they were read as portrait display points) go through
 * fl_synth_point and this, so a gesture's fingers and a tap at the same place land on the same point. */
static inline void fl_synth_delivered(long orientation, int in_scene, double display_x, double display_y, double *x, double *y) {
    *x = display_x; *y = display_y;
    if (in_scene) fl_display_to_scene(orientation, x, y);
}
#endif
