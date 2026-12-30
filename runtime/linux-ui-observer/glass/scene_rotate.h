/* The glass hints of a rotated scene (glass_hint.m). Pure C, host-tested (canon/stack/runner/tests/test_glass_scene_rotate.py).
 *
 * The app lays a landscape scene out in landscape points (874x402); DisplayHost draws it turned onto the portrait panel, and
 * the glass filter there is handed its capture box in PANEL points (MEASURED lab 3 on 4.38.1, Moonlight: coarse=327,11,45x849
 * for the 874x54 navigation bar). Hints written in scene points matched no capture, and the unmatched glass was drawn as one
 * capsule over the whole box. So the hints of a rotated scene are written in panel points: rects, the corner radii's order
 * and the highlight angles take the compositor's quarter turn (screen_geometry.h fl_scene_to_display, as the touch route).
 * Orientations are UIInterfaceOrientation: 1 portrait, 2 upside down, 3 landscape right, 4 landscape left. */
#ifndef FROSTLINE_GLASS_SCENE_ROTATE_H
#define FROSTLINE_GLASS_SCENE_ROTATE_H

/* The turn to apply for a scene of w x h points whose interface orientation reads `orientation`: 1 (none) unless the size
 * agrees with it, and for a view service with no scene (0). */
static int gh_panel_turn(long orientation, double w, double h) {
    if ((orientation == 3 || orientation == 4) && w > h) return (int)orientation;
    if (orientation == 2 && w <= h) return 2;
    return 1;
}

/* Windows DisplayHost hosts on the UNROTATED panel instead of in the turned scene layer: the keyboard window (UIWindowLevel 1e7;
 * the band is the one genuine_ca_output.m's cvKeyboardPanelHosted uses, keep them equal). Such a window's layers are already in
 * panel points (a landscape keyboard's window is the 208x874 strip at the panel's left edge, MEASURED lab 7 r15, Moonlight), so
 * its hints take no scene turn: turned again they landed at -472,0 874x208, matched no capture box ("panel unhinted, left plain")
 * and the keyboard's glass stayed an unblurred see-through backdrop (dark here, light on the Mac). */
static int gh_window_panel_hosted(double level) { return level >= 1e6 && level < 1e8; }

/* A rect in the scene (sw x sh points) to the same rect on the portrait panel. */
static void gh_panel_rect(int turn, double sw, double sh, double *x, double *y, double *w, double *h) {
    double sx = *x, sy = *y, rw = *w, rh = *h;
    if (turn == 3) { *x = sh - sy - rh; *y = sx; *w = rh; *h = rw; }
    else if (turn == 4) { *x = sy; *y = sw - sx - rw; *w = rh; *h = rw; }
    else if (turn == 2) { *x = sw - sx - rw; *y = sh - sy - rh; }
}

/* Corner radii in the order top-left, top-right, bottom-left, bottom-right: scene order in, panel order out. */
static void gh_panel_corners(int turn, double r[4]) {
    static const unsigned char from[5][4] = {{0, 1, 2, 3}, {0, 1, 2, 3}, {3, 2, 1, 0}, {2, 0, 3, 1}, {1, 3, 0, 2}};
    double in[4] = {r[0], r[1], r[2], r[3]};
    for (int i = 0; i < 4; i++) r[i] = in[from[turn < 1 || turn > 4 ? 1 : turn][i]];
}

/* What the corners of a glass are when none of its layers names a radius. Core Animation's own word for a capsule is a corner radius that
 * is no number (MEASURED iOS 26.5 and 27.2: the tab bar's platter and the lens in it); 0 is a square corner (the side column of a split view on
 * the opened iPhone Duo, which had a big round shape in it here and is flat on Apple's). -1 is DisplayHost's capsule, and 0 on all four is
 * that too, so a square glass says the smallest radius that is written: a hundredth of a point. */
static void gh_unrounded_corners(int capsule, double r[4]) {
    for (int i = 0; i < 4; i++) r[i] = capsule ? -1 : 0.01;
}

/* A highlight's light angle, radians, counterclockwise as seen (DisplayHost glass_cpu.c: light = (cos a, -sin a), y down). */
static double gh_panel_angle(int turn, double a) {
    const double quarter = 1.57079632679489661923;
    return turn == 3 ? a - quarter : turn == 4 ? a + quarter : turn == 2 ? a + 2 * quarter : a;
}
#endif
