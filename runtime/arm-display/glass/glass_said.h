/* What this phone drew of each glass and of each soft edge (iOS 26's bars: variableBlur) in its last render, layer by layer, for the scene feed
 * (arm-genuine-ca/scene_glass.h).
 *
 * The layers do not say it. The glass takes its shapes and its material from the app's own words (glass_hint.m, ten times a second), so
 * while a sheet or a page moves it is drawn some points off its layer, or not at all, and its brightness follows the page below over a
 * quarter of a second. A reader that draws the scene itself can only be right about a moving glass when it is told.
 *
 * Pure C, no Darwin call: compiled and driven on the host by canon/stack/runner/tests/test_glass_said.py. One thread writes and reads it, the
 * one that renders (fg_gb_render, then the tap's walk after the render). */
#ifndef FROSTLINE_GLASS_SAID_H
#define FROSTLINE_GLASS_SAID_H

#include <math.h>
#include <stdint.h>
#include <string.h>

#define FG_SAID_MAX 32      /* glasses remembered; the longest unsaid one makes room */
#define FG_SAID_SHAPES 8    /* FG_MAX_SHAPES */
#define FG_SAID_FACE 14
#define FG_SAID_TINT 21

typedef struct {
    uint64_t layer;         /* the CA::Render::Layer it belongs to, as the tap knows it; 0: a free place */
    uint32_t gen;           /* the render that said it */
    int32_t drawn;          /* 0: left as the plain backdrop; 1: a glass; 2: a soft edge, `soft` */
    float soft[5];          /* x, y, w, h in points, and the blur's sigma in points at the top, none at the bottom (glass_cpu.c fg_vblur) */
    int32_t n, flat, odd;   /* shapes; no lens; what the words below leave out (scene_glass.h) */
    float shape[FG_SAID_SHAPES][9];   /* points on the screen: x, y, w, h, radii top left, top right, bottom left, bottom right, continuous */
    float hh, smooth;
    int32_t has_cap; float cap[4];    /* the backdrop's rect */
    float face[FG_SAID_FACE];         /* black, white, saturation, fill r g b a, blur, refraction opacity, inner amount, inner height, shadow
                                       * opacity, shadow radius, holding tone (the clamp is `clamp`) */
    float clamp;
    int32_t has_tint; float tint[FG_SAID_TINT];   /* the colour matrix over it and its opacity */
    uint32_t tinted;                  /* the shapes it goes over, a bit each */
    float luma, luma_to;              /* the brightness it was drawn for, and the one it moves towards (FG_SAID_EASE a second) */
} fg_said;

#define FG_SAID_EASE 1.8f   /* glass_cpu.c fg_render: 0.45 in 250 ms */

typedef struct { fg_said said[FG_SAID_MAX]; } fg_said_table;

static inline uint64_t fg_said_word(uint64_t p, unsigned off) {
    uint64_t v = 0;
    if (p < 0x1000 || (p & 7) || p >> 48) return 0;
    memcpy(&v, (const void *)(uintptr_t)(p + off), sizeof v); return v;
}
/* The render layer of the node a filter is drawn for. READ in QuartzCore 23F77: Renderer::alloc_layer (+0x6a7dc) puts the render layer at +0x18 of
 * the node. While the layer is animated that one is a copy with this moment's values (Updater::prepare_layer0), and Updater::layer_node
 * (+0xd6648) takes the handle at +0x98, which the copy shares, and the committed layer from the handle's +0x10. */
enum { FG_SAID_NODE_LAYER = 0x18, FG_SAID_LAYER_HANDLE = 0x98, FG_SAID_HANDLE_LAYER = 0x10 };
static inline uint64_t fg_said_layer(const void *node) {
    uint64_t l = fg_said_word((uint64_t)(uintptr_t)node, FG_SAID_NODE_LAYER), h = fg_said_word(l, FG_SAID_LAYER_HANDLE), own = fg_said_word(h, FG_SAID_HANDLE_LAYER);
    return own ? own : l;
}
/* the instructions those three places were read from; another QuartzCore has others and says nothing */
#define FG_SAID_AT_NODE 0x6a7d8
#define FG_SAID_AT_HANDLE 0xd6648
static inline int fg_said_known(const void *at_node, const void *at_handle) {
    static const uint32_t node[4] = {0xa9005a9f, 0xf94012e9, 0xa9012697, 0xf900129f}, handle[4] = {0xf9404c15, 0xb4000095, 0xf9400aa8, 0xeb00011f};
    return !memcmp(at_node, node, sizeof node) && !memcmp(at_handle, handle, sizeof handle);
}
/* one pass over a glass has ended. In one render a glass can have several passes (a smaller capture first, a repeat): one that drew it counts */
static inline void fg_said_note(fg_said_table *t, const fg_said *s) {
    if (!s->layer) return;
    fg_said *at = NULL, *old = &t->said[0];
    for (int i = 0; i < FG_SAID_MAX && !at; i++) {
        fg_said *q = &t->said[i];
        if (q->layer == s->layer) at = q;
        else if (!q->layer) { if (old->layer) old = q; }
        else if (old->layer && (int32_t)(q->gen - old->gen) < 0) old = q;
    }
    if (at && at->gen == s->gen && at->drawn && !s->drawn) return;
    *(at ? at : old) = *s;
}
/* the brightness dt seconds after it was told as `from`, on its way to `to` */
static inline float fg_said_luma(float from, float to, double dt) {
    float d = dt > 0 ? (float)(dt * FG_SAID_EASE) : 0;
    return from < to ? fminf(to, from + d) : fmaxf(to, from - d);
}
#endif
