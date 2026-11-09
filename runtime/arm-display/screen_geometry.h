/* frostline canon4.2: logical points and render scale of the one owned display. Every 320x640 site
 * (DisplayHost, the FrontBoard host scene, the provider lease check, the IOHID touch injector, the probe, the glass
 * bench) reads this header. Default: the iPhone 17 class screen, 402 x 874 pt, rendered at 1x (1 px = 1 pt).
 * iPhone 17 (iPhone18,3) is 1206 x 2622 px at 3x on the device and the Mac simulator; see
 * a private note. Scale > 1 needs the phase 2 changes listed below. */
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
#error "scale > 1 needs phase 2: ca_display_info.h, genuine_ca_output.m, owned_portrait_policy.h, glass units"
#endif
#endif
