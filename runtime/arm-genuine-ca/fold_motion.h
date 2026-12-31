/* What is seen while a phone with two screens folds (screen_geometry.h FROSTLINE_SCREENS): the painter and its times. Plain C, no pixel of
 * Apple's: the host tests compile it alone.
 *
 * MEASURED on Apple's iPhone Duo simulator (iOS 27.2 24B91016s, two films of 1.2 s folds, frame by frame): the app keeps its picture, and
 * iOS changes how the screens show it. The part of a screen that swings with the hinge is seen from the side: from the fold (the outer
 * screen: from its edge at the spine) to the far edge its brightness falls in a straight line, its blur grows, and its edges draw in.
 *   opening   the outer screen does this until it is black, 1.09 s. The inner one lights 0.42 s after it began; its half with the clock is
 *             sharp and as bright as ever 0.35 s later, the half that swings is flat 0.96 s after it lit
 *   closing   the inner screen, sharp all the while, dims to black in 0.42 s, and then the outer one comes as it went, in 0.45 s
 *   half <-> open   the half that swings goes a part of that way and comes back
 * A phone here shows one of its screens at a time. So opening changes from the outer to the inner picture where both are equally bright. */
#ifndef FROSTLINE_FOLD_MOTION_H
#define FROSTLINE_FOLD_MOTION_H
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* How a screen shows its picture: all 0 but gain 1 is the picture itself. */
typedef struct {
    float gain;     /* brightness of the part that lies still, 0 to 1 */
    float fall;     /* how much of it is gone at the far edge */
    float blur;     /* the blur at the far edge, in points (one standard deviation) */
    float inset;    /* how far the sides have drawn in at the far edge, in points */
} fm_look;

enum { FM_LEVELS = 7 };
typedef struct { uint8_t *at[FM_LEVELS]; int w[FM_LEVELS], h[FM_LEVELS]; uint8_t *turned, *out; int W, H; } fm_room;

static inline void fm_free(fm_room *r) { free(r->turned); free(r->out); for (int i = 0; i < FM_LEVELS; i++) free(r->at[i]); memset(r, 0, sizeof *r); }
static inline int fm_make(fm_room *r, int w, int h) {   /* W is across the hinge, H along the way from the spine to the far edge */
    if (r->W == w && r->H == h) return 1;
    fm_free(r);
    if (w < 8 || h < 8 || !(r->turned = malloc((size_t)w * h * 4)) || !(r->out = malloc((size_t)w * h * 4))) { fm_free(r); return 0; }
    r->W = w; r->H = h;
    for (int i = 0; i < FM_LEVELS; i++) {
        r->w[i] = i ? (r->w[i - 1] + 1) / 2 + 2 : w; r->h[i] = i ? (r->h[i - 1] + 1) / 2 + 2 : h;   /* one point of black around each smaller one */
        if (!(r->at[i] = calloc(1, (size_t)r->w[i] * r->h[i] * 4))) { fm_free(r); return 0; }
    }
    return 1;
}
/* level I from the one above it: 1 3 3 1 each way, black beyond the edges */
static inline void fm_halve(fm_room *r, int i) {
    const uint8_t *s = r->at[i - 1]; const int sw = r->w[i - 1], sh = r->h[i - 1], dw = r->w[i], dh = r->h[i]; uint8_t *d = r->at[i];
    static const int tap[4] = {1, 3, 3, 1};
    memset(d, 0, (size_t)dw * dh * 4);
    uint16_t *row = malloc((size_t)sw * 4 * sizeof *row); if (!row) return;
    for (int y = 0; y < dh; y++) {
        memset(row, 0, (size_t)sw * 4 * sizeof *row); int any = 0;
        for (int k = 0; k < 4; k++) {
            const int sy = (y - 1) * 2 - 1 + k; if (sy < 0 || sy >= sh) continue;
            const uint8_t *p = s + (size_t)sy * sw * 4; const int m = tap[k]; any = 1;
            for (int x = 0; x < sw * 4; x++) row[x] = (uint16_t)(row[x] + p[x] * m);
        }
        if (!any) continue;
        uint8_t *q = d + (size_t)y * dw * 4;
        for (int x = 0; x < dw; x++) for (int c = 0; c < 3; c++) {
            uint32_t v = 0; for (int k = 0; k < 4; k++) { const int sx = (x - 1) * 2 - 1 + k; if (sx >= 0 && sx < sw) v += row[sx * 4 + c] * (uint32_t)tap[k]; }
            q[x * 4 + c] = (uint8_t)((v + 32) >> 6);
        }
    }
    free(row);
}
/* where the point P of the picture lies on level I (each is half as large, one point of black around it) */
static inline float fm_place(float p, int i) { while (i-- > 0) p = p * .5f + 1.f; return p; }
/* TURNED (W x H, the far edge last) as LOOK shows it, into OUT. START: the row of the fold, where the part that swings begins. */
static inline int fm_paint_upright(fm_room *r, const fm_look *look, float start) {
    const int W = r->W, H = r->H; const float reach = (float)H - start;
    const int first = start < 0 ? 0 : (int)start;
    const uint32_t still = (uint32_t)lroundf(look->gain * 256);
    uint8_t *base = r->at[0];
    memcpy(base, r->turned, (size_t)W * H * 4);
    if (look->inset > 0) for (int y = first; y < H; y++) {   /* seen from the side: narrower the farther it is from the fold */
        const float d = ((float)y + .5f - start) / reach, in = look->inset * (d > 0 ? d : 0), step = (float)W / ((float)W - 2 * in);
        const uint8_t *s = r->turned + (size_t)y * W * 4; uint8_t *q = base + (size_t)y * W * 4;
        float at = (.5f - in) * step - .5f;
        for (int x = 0; x < W; x++, at += step, q += 4) {
            const int i = (int)floorf(at); const int f = (int)((at - (float)i) * 256);
            for (int c = 0; c < 3; c++) {
                const int a = i >= 0 && i < W ? s[i * 4 + c] : 0, b = i + 1 >= 0 && i + 1 < W ? s[i * 4 + 4 + c] : 0;
                q[c] = (uint8_t)((a * (256 - f) + b * f) >> 8);
            }
        }
    }
    int deep = 0; if (look->blur > .3f) { deep = 1 + (int)ceilf(log2f(look->blur > 1 ? look->blur : 1)); if (deep > FM_LEVELS - 1) deep = FM_LEVELS - 1; }
    for (int i = 1; i <= deep; i++) fm_halve(r, i);
    for (int y = 0; y < H; y++) {
        uint8_t *q = r->out + (size_t)y * W * 4; const uint8_t *s = base + (size_t)y * W * 4;
        float d = ((float)y + .5f - start) / reach; if (d < 0) d = 0;
        const uint32_t g = (uint32_t)lroundf(look->gain * (1 - look->fall * d) * 256);
        const float sigma = look->blur * d;
        if (sigma < .3f) { const uint32_t m = d > 0 ? g : still; for (int x = 0; x < W * 4; x++) q[x] = (uint8_t)((s[x] * m) >> 8); continue; }
        /* level i is about as soft as a blur of 0.95 * 2^(i-1) points; between two levels the two are mixed */
        float level = sigma < .95f ? sigma / .95f : 1 + log2f(sigma / .95f); if (level > (float)deep) level = (float)deep;
        const int i = (int)level < deep ? (int)level : deep - 1; const int mix = (int)((level - (float)i) * 256);
        const uint8_t *up[2][2]; int fy[2]; float x0[2], dx[2];
        for (int k = 0; k < 2; k++) {
            const float ly = fm_place((float)y + .5f, i + k) - .5f; int j = (int)floorf(ly); fy[k] = (int)((ly - (float)j) * 256);
            const int h = r->h[i + k], w = r->w[i + k]; const int j1 = j + 1 < h ? j + 1 : h - 1; j = j < 0 ? 0 : j < h ? j : h - 1;
            up[k][0] = r->at[i + k] + (size_t)j * w * 4; up[k][1] = r->at[i + k] + (size_t)j1 * w * 4;
            x0[k] = fm_place(.5f, i + k) - .5f; dx[k] = 1.f / (float)(1 << (i + k));
        }
        for (int x = 0; x < W; x++, q += 4) {
            uint32_t v[2][3];
            for (int k = 0; k < 2; k++) {
                const float lx = x0[k] + dx[k] * (float)x; const int j = lx > 0 ? (int)lx : 0, w = r->w[i + k]; const uint32_t f = lx > 0 ? (uint32_t)((lx - (float)j) * 256) : 0;
                const int a = (j < w ? j : w - 1) * 4, b = (j + 1 < w ? j + 1 : w - 1) * 4;
                for (int c = 0; c < 3; c++)
                    v[k][c] = ((up[k][0][a + c] * (256 - f) + up[k][0][b + c] * f) * (uint32_t)(256 - fy[k]) + (up[k][1][a + c] * (256 - f) + up[k][1][b + c] * f) * (uint32_t)fy[k]) >> 8;
            }
            for (int c = 0; c < 3; c++) q[c] = (uint8_t)((((v[0][c] * (uint32_t)(256 - mix) + v[1][c] * (uint32_t)mix) >> 8) * g) >> 16);
        }
    }
    for (size_t i = 3; i < (size_t)W * H * 4; i += 4) r->out[i] = 255;
    return 1;
}
/* The way from the spine to the far edge on a screen's glass, and the point on it where the part that swings begins. */
typedef struct { int down; int back; float start; } fm_side;   /* down: along the rows (y), else along x; back: towards 0 */
/* SRC (w x h, four bytes a point) as LOOK shows it, into DST. 0: no memory, DST untouched. */
static inline int fm_paint(fm_room *r, const uint8_t *src, uint8_t *dst, int w, int h, const fm_look *look, const fm_side *side) {
    const int W = side->down ? w : h, H = side->down ? h : w;
    if (!fm_make(r, W, H)) return 0;
    for (int y = 0; y < h; y++) {
        const uint32_t *s = (const uint32_t *)(const void *)(src + (size_t)y * w * 4); uint32_t *t = (uint32_t *)(void *)r->turned;
        if (side->down) memcpy(t + (size_t)(side->back ? H - 1 - y : y) * W, s, (size_t)w * 4);
        else if (side->back) for (int x = 0; x < w; x++) t[(size_t)(H - 1 - x) * W + y] = s[x];
        else for (int x = 0; x < w; x++) t[(size_t)x * W + y] = s[x];
    }
    if (!fm_paint_upright(r, look, side->start * (float)H)) return 0;
    for (int y = 0; y < h; y++) {
        uint32_t *d = (uint32_t *)(void *)(dst + (size_t)y * w * 4); const uint32_t *t = (const uint32_t *)(const void *)r->out;
        if (side->down) memcpy(d, t + (size_t)(side->back ? H - 1 - y : y) * W, (size_t)w * 4);
        else if (side->back) for (int x = 0; x < w; x++) d[x] = t[(size_t)(H - 1 - x) * W + y];
        else for (int x = 0; x < w; x++) d[x] = t[(size_t)x * W + y];
    }
    return 1;
}
/* The times, in seconds, and what a screen looks like then: fitted to each picture of the films. Between two rows it is a straight line. */
typedef struct { float t; fm_look look; } fm_key;
static const fm_key fm_outer_goes[] = {   /* from the start of the fold */
    {0, {1, 0, 0, 0}}, {.047f, {1, .09f, 5, 5.5f}}, {.095f, {1, .15f, 8, 9.2f}}, {.28f, {.99f, .29f, 16, 15}}, {.36f, {.99f, .37f, 21, 19}},
    {.44f, {1, .41f, 22, 20.5f}}, {.52f, {.80f, .57f, 33, 25}}, {.61f, {.64f, .66f, 38, 28}}, {.655f, {.56f, .72f, 43, 29.5f}}, {.70f, {.48f, .77f, 46, 31.8f}},
    {.77f, {.40f, .83f, 50, 31.8f}}, {.825f, {.32f, .90f, 62, 31.8f}}, {.89f, {.24f, .99f, 62, 33}}, {.99f, {.12f, 1, 62, 42}}, {1.09f, {0, 1, 62, 42}}};
static const fm_key fm_inner_comes[] = {   /* from when it lights */
    {0, {0, 1, 71, 61}}, {.03f, {.09f, 1, 71, 61}}, {.065f, {.30f, 1, 71, 61}}, {.09f, {.50f, .98f, 65, 56.5f}}, {.115f, {.59f, .99f, 64, 53.5f}},
    {.165f, {.78f, .98f, 60, 52.8f}}, {.20f, {.86f, .98f, 58, 52.8f}}, {.25f, {.93f, .97f, 54, 48}}, {.35f, {.99f, .93f, 49, 43}}, {.48f, {1, .74f, 44, 36}},
    {.55f, {1, .66f, 40, 32.5f}}, {.63f, {1, .55f, 40, 23}}, {.81f, {1, .29f, 20, 14.5f}}, {.92f, {1, .14f, 11, 7}}, {.95f, {1, .09f, 9, 4}}, {.99f, {1, 0, 0, 0}}};
static const fm_key fm_inner_goes[] = {
    {0, {1, 0, 0, 0}}, {.07f, {.85f, 0, 0, 0}}, {.14f, {.70f, 0, 0, 0}}, {.18f, {.61f, 0, 0, 0}}, {.22f, {.52f, 0, 0, 0}}, {.25f, {.44f, 0, 0, 0}},
    {.32f, {.32f, 0, 0, 0}}, {.34f, {.21f, 0, 0, 0}}, {.35f, {.15f, 0, 0, 0}}, {.38f, {.06f, 0, 0, 0}}, {.42f, {0, 0, 0, 0}}};
static const fm_key fm_outer_comes[] = {
    {0, {0, .24f, 20, 16}}, {.01f, {.18f, .24f, 20, 16}}, {.03f, {.25f, .28f, 20, 16}}, {.04f, {.31f, .27f, 17, 16.5f}}, {.075f, {.47f, .23f, 11, 14}},
    {.11f, {.63f, .23f, 12, 12}}, {.14f, {.75f, .16f, 10, 10.5f}}, {.175f, {.91f, .12f, 8, 7.5f}}, {.21f, {.95f, .08f, 5, 6}}, {.24f, {.99f, .02f, 0, 0}}, {.26f, {1, 0, 0, 0}}};
static const fm_key fm_inner_half[] = {
    {0, {1, 0, 0, 0}}, {.17f, {1, .06f, 7, 2}}, {.32f, {1, .11f, 13, 3}}, {.51f, {1, .17f, 18, 4.5f}}, {.82f, {1, .27f, 21, 11}}, {1.08f, {1, .35f, 22, 19}},
    {1.275f, {1, .44f, 22, 25}}, {1.425f, {1, .50f, 27, 27}}, {1.63f, {1, .46f, 23, 26}}, {1.66f, {1, .42f, 21, 25}}, {1.69f, {1, .33f, 20, 19}}, {1.725f, {1, .24f, 15, 14}},
    {1.76f, {1, .16f, 12, 8}}, {1.79f, {1, .10f, 9, 4.5f}}, {1.83f, {1, .06f, 5, 4}}, {1.92f, {1, 0, 0, 0}}};
static inline fm_look fm_between(const fm_key *k, int n, float t) {
    if (t <= k[0].t) return k[0].look;
    for (int i = 1; i < n; i++) if (t < k[i].t) {
        const float f = (t - k[i - 1].t) / (k[i].t - k[i - 1].t); const fm_look a = k[i - 1].look, b = k[i].look;
        return (fm_look){a.gain + (b.gain - a.gain) * f, a.fall + (b.fall - a.fall) * f, a.blur + (b.blur - a.blur) * f, a.inset + (b.inset - a.inset) * f};
    }
    return k[n - 1].look;
}
/* the moment of a fold: how long after its start the other screen's picture is the one that is shown, when that screen lit, and the end */
typedef enum { FM_STILL, FM_OPENS, FM_CLOSES, FM_HALF } fm_fold;
#define FM_OF(k, t) fm_between(k, (int)(sizeof(k) / sizeof(k)[0]), t)
static const struct { float turns, lit, ends; } fm_times[] = {{0, 0, 0}, {.54f, .42f, 1.41f}, {.42f, .47f, .73f}, {9, 0, 1.92f}};
/* What is seen T seconds after FOLD began: *OTHER 1, the screen it goes to, 0 the one it comes from, and *LOOK how. 0: it is over. */
static inline int fm_at(fm_fold fold, float t, int *other, fm_look *look) {
    *other = 1; *look = (fm_look){1, 0, 0, 0};
    if (fold <= FM_STILL || fold > FM_HALF || t >= fm_times[fold].ends) return 0;
    if (t < 0) t = 0;
    *other = t >= fm_times[fold].turns;
    const float since = t - fm_times[fold].lit;
    *look = fold == FM_HALF ? FM_OF(fm_inner_half, t) : fold == FM_OPENS ? *other ? FM_OF(fm_inner_comes, since) : FM_OF(fm_outer_goes, t)
          : *other ? FM_OF(fm_outer_comes, since) : FM_OF(fm_inner_goes, t);
    return 1;
}
/* the sides of the two screens, as their glass lies in the phone: the outer one's spine is at its left edge, all of it swings; the inner one lies on
 * its side there, its clock's half (the upper rows) lies still */
static inline fm_side fm_side_of(int outer) { return outer ? (fm_side){0, 0, 0} : (fm_side){1, 0, .42f}; }

/* A fold that is being shown. The caller's thread is one; BEGUN is set by another one (genuine_ca_output.m). */
typedef struct {
    fm_fold fold; double begun;        /* seconds */
    uint8_t *kept; int w, h;           /* the last picture of the screen it comes from, once the other one is drawn */
    uint8_t *shown; size_t room;       /* what was painted last */
    fm_room paint;
} fm_play;
static inline void fm_end(fm_play *p) { free(p->kept); free(p->shown); fm_free(&p->paint); memset(p, 0, sizeof *p); }
/* the screen changes: PICTURE is the last one of the old screen */
static inline void fm_keep(fm_play *p, const uint8_t *picture, int w, int h) {
    if (p->fold <= FM_STILL || p->kept || !picture || !(p->kept = malloc((size_t)w * h * 4))) return;
    memcpy(p->kept, picture, (size_t)w * h * 4); p->w = w; p->h = h;
}
/* What leaves the phone at NOW for PICTURE (*W x *H, the lit screen's): PICTURE itself, or what the fold makes of it, with its size in *W and *H.
 * OUTER: the lit screen is the outer one. *OVER: the fold has been shown (the caller ends it). An app that is late with its picture leaves the
 * phone dark, as long as LATE seconds. */
static inline const uint8_t *fm_show(fm_play *p, double now, double late, const uint8_t *picture, int *w, int *h, int outer, int *over) {
    int other; fm_look look; const float t = (float)(now - p->begun); const uint8_t *from = picture; int fw = *w, fh = *h;
    const int plays = fm_at(p->fold, t, &other, &look), waits = p->fold != FM_HALF && !p->kept;   /* the other screen has no picture yet */
    *over = 0;
    if (p->fold <= FM_STILL || (!plays && !(waits && t < fm_times[p->fold].ends + late))) { *over = 1; return picture; }
    if (waits && (other || !plays)) { look = p->fold == FM_OPENS ? FM_OF(fm_outer_goes, t) : FM_OF(fm_inner_goes, t); other = 0; }
    if (!other && p->kept) { from = p->kept; fw = p->w; fh = p->h; outer = !outer; }
    const size_t need = (size_t)fw * fh * 4;
    if (p->room < need) { uint8_t *b = realloc(p->shown, need); if (!b) { *over = 1; return picture; } p->shown = b; p->room = need; }
    const fm_side side = fm_side_of(outer);
    if (!fm_paint(&p->paint, from, p->shown, fw, fh, &look, &side)) { *over = 1; return picture; }
    *w = fw; *h = fh; return p->shown;
}
#endif
