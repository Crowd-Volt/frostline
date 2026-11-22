/* frostline canon4.2: logical points and render scale of the one owned display. Every 320x640 site
 * (DisplayHost, the FrontBoard host scene, the provider lease check, the IOHID touch injector, the probe, the glass
 * bench) reads this header. Default: the iPhone 17 class screen, 402 x 874 pt, rendered at 1x (1 px = 1 pt).
 * iPhone 17 (iPhone18,3) is 1206 x 2622 px at 3x on the device and the Mac simulator; see
 * a private note. Apps can be told 2x or 3x (fl_screen_app_scale, below); the framebuffer stays 1x. */
#ifndef FROSTLINE_SCREEN_GEOMETRY_H
#define FROSTLINE_SCREEN_GEOMETRY_H
#ifndef FL_SCREEN_PT_W
#define FL_SCREEN_PT_W 402
#endif
#ifndef FL_SCREEN_PT_H
#define FL_SCREEN_PT_H 874
#endif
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
/* iPhone 17 portrait safe area in points (MEASURED in the Mac reference layer dump: header at y 62, UITabBar 83 =
 * 49 + 34). Used only by the opt-in scene safe-area fallback (FROSTLINE_SCENE_SAFE_AREA, host_scene.m). */
#define FL_SAFE_TOP 62.0
#define FL_SAFE_BOTTOM 34.0
#if FL_SCREEN_SCALE != 1
#error "FL_SCREEN_SCALE is the framebuffer's scale and stays 1; the scale apps see is fl_screen_app_scale() below"
#endif
/* lab 3 v126 (screen scale phase 2): the scale APPS are told, 1..3 (LINUX_DISPLAY_SCREEN_SCALE, set by run.py --screen-scale;
 * unset = 1). With N > 1 the genuine CA virtual display is 402N x 874N px, so every app-side producer agrees: CADisplay's mode
 * (pixel size), MobileGestalt main-screen-width/height/scale (SIMULATOR_MAINSCREEN_*, read by -[CADisplayMode preferredScale]
 * for the main display: QuartzCore 23F77 0x17000, MEASURED by disassembly), FBSDisplayConfiguration (pixelSize 402N x 874N,
 * scale N, bounds 402 x 874 pt) and UIScreen. UIKit then draws backing stores at N. Everything DisplayHost owns stays in points
 * at 1x: its hosted root, the render buffer, the framebuffer, present records, recordings, screenshots, the touch injector and
 * the ui-tree; QuartzCore's composite samples the Nx backing stores down into the 1x framebuffer (lab 3 v125 cost table:
 * REPORT-v125-screen-scale.md). Returns 0 for a malformed value (callers refuse to start). */
#include <stdlib.h>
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
#endif
