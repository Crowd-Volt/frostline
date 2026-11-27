/* The floating tab bar's glyphs (glass_hint.m gh_drop_vibrant): which ones get their backdrop-aware vibrantColorMatrix
 * replaced, and the colour that takes its place. Pure C, host-tested (canon/stack/runner/tests/test_glass_tab_glyph.py).
 *
 * A vibrantColorMatrix colours the pixels UNDER a glyph; the glyph only gives the mask. In CA's software renderer there is
 * nothing under these glyphs at 1x and 2x, so they come out empty: the unselected ones beside the lens's destOut sibling
 * (MEASURED g62), the selected ones in the lens portal's pass (MEASURED lab 3 on 4.38: a red layer under SelectedContentView
 * draws both glyphs black, no filter draws them white). The replacement is the matrix applied to the grey the glyph sits on,
 * set as a contents multiply on the white template contents: c = clamp(M [g g g 1]). */
#ifndef FROSTLINE_GLASS_TAB_GLYPH_H
#define FROSTLINE_GLASS_TAB_GLYPH_H
#include <string.h>

enum { GH_TAB_GLYPH_NONE, GH_TAB_GLYPH_PLAIN, GH_TAB_GLYPH_SELECTED };

/* platter, content: class names of the glyph's great-grandparent and grandparent layers' views. */
static int gh_tab_glyph_kind(const char *platter, const char *content) {
    static const char suffix[] = "ContentView";
    if (!platter || !content || strcmp(platter, "UIKit._UITabBarPlatterView")) return GH_TAB_GLYPH_NONE;
    size_t n = strlen(content), s = sizeof(suffix) - 1;
    if (n < s || strcmp(content + n - s, suffix)) return GH_TAB_GLYPH_NONE;
    return strstr(content, "Selected") ? GH_TAB_GLYPH_SELECTED : GH_TAB_GLYPH_PLAIN;
}

/* The grey under a glyph. Unselected: the platter's face (MEASURED parity probe glass faces: light ~0.88, dark ~0.20).
 * Selected: the selection pill. Light, MEASURED: the pinned Mac captures' pill is 237/255 = 0.93, and ntfy's selected matrix at
 * 0.93 gives its Mac glyph colour (0,120,101); at 0.88 it would give (0,114,95). Dark, no Mac capture of a dark tab bar is
 * pinned: MEASURED on 4.38.1's 3x native render, which draws the vibrant filter itself: pill 57/255 = 0.22, glyph
 * (3,158,139). */
static double gh_tab_glyph_under(int kind, int light) {
    if (kind == GH_TAB_GLYPH_SELECTED) return light ? 0.93 : 0.22;
    return light ? 0.88 : 0.20;
}

/* m: a CAColorMatrix (4 rows of r g b a bias); rgb: the contents multiply colour. */
static void gh_tab_glyph_tint(const float m[20], double under, double rgb[3]) {
    for (int k = 0; k < 3; k++) {
        float g = (float)under, v = (m[k * 5] + m[k * 5 + 1] + m[k * 5 + 2]) * g + m[k * 5 + 3] + m[k * 5 + 4];
        rgb[k] = v < 0 ? 0 : v > 1 ? 1 : v;
    }
}
#endif
