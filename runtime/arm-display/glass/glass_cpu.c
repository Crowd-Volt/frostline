/* Frostline CPU Liquid Glass (glass-parity phase B). See glass_cpu.h and glass-parity/spec.md §4.
 *
 * Per shape group, per frame:
 *  1 capture   region = union bbox grown by m = 0.2h, clipped; sharp copy + 2x2 box downsample (0.5 px/pt)
 *  2 blur      Core Animation's own: the downsample halved level by level, each pixel read between two levels, wider in the middle of the
 *              shape than at its edge (fg_blur_levels); float32x4 per pixel, NEON on arm64
 *  3 lens      SDF (capsule union) + outward normal tables cached per geometry; inner refraction (a circular bezel over the
 *              material's InnerRefractionHeight, inward by its InnerRefractionAmount), outer refraction over 0.125h; bilinear
 *              sampling of blurred / sharp backdrop
 *  4 face      lab 2 glass phase N: the app's own glassBackground inputs (saturation, levels on the luma, fill colour), adapted
 *              to the backdrop luma (§3.3: 1/31 quantized, re-measured every 250 ms, eased over 250 ms); fg_material
 *  5 tint      drawn by glass_ca.c from the group's own tint matrix (fg_tint_over)
 *  6 rim       two diagonal specular lobes (upper-left, lower-right on screen) + thin backdrop-coloured rim
 *  7 shadow    lab 2 t128: the offset shape's alpha, blurred (0.146 x app's SDRShadowOpacity^0.308, sigma 2/3 of its ShadowRadius, 8 pt
 *              down), out to 2.4 sigma past the capture region from a cached ring table (fg_shadow_ring)
 *  8 reuse     64-bit hash of the captured backdrop + face state; unchanged -> copy the cached tile
 */
#include "glass_cpu.h"
#include "sdf_grid.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#if defined(__aarch64__)
#include <arm_neon.h>
#endif

static double fg_ms(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6;
}

void fg_default_tuning(fg_tuning *t) {
    /* Geometry (lens, rim, shadow): calibrated in phase B (lab 2, 2026-11-04) against the iOS 26.5 references; generic per shape.
     * Shadow stays at the MEASURED inputSDRShadowOpacity (0.08). */
    t->blur_k = 1.6f;          /* READ in QuartzCore 23F77, see fg_blur_level */
    t->inner_scale = 1.f;      /* glass-3: the material's own InnerRefractionAmount (see fg_geometry) */
    t->outer_scale = 0.5f;     /* x (0.2h * 0.3) */
    t->rim_intensity = 0.20f;
    t->rim_band_pt = 1.5f;
    t->rim_color_mix = 0.60f;
    t->shadow_opacity = 0.08f;
    t->shadow_model = 1.f; t->shadow_gain = 0.146f; t->shadow_pow = 0.308f; t->shadow_sigk = 0.667f; t->shadow_off_pt = 8.f;   /* lab 2 t128 (glass_cpu.h) */
    t->bgra = 1.f; t->half_res = 1.f; t->half_band_pt = 6.f;
    t->tint_on = 1.f; t->smooth_on = 1.f; t->smooth_scale = 1.f;
    t->morph_match = 1.f; t->devout_on = 1.f; t->smooth_lattice = 1.f;
    /* lab 2 glass phase N: the one material model (see fg_tuning). The dark adaptation is the spec 3.3 luma model MEASURED on the
     * genuine UIKit in the iOS 26.5 sim (14 glassBackground instances: white = 0.45 + L, black = max(0.10, white - 0.60),
     * fill = 0.25 + 5/14 L, L <= 0.45), written relative to the app's own inputs. The rest is fit to the parity probe (phase N). */
    /* Fit (Nelder-Mead, offline on 55 DisplayHost backdrop dumps vs the sim, median |diff| inside the glass; light 27 elements 14.0 -> 8.7,
     * dark 28 elements 14.1 -> 10.1 against the phase M renderer on the same dumps). Dark-range face: relative adaptation (0.87 of the
     * way to the app's own level), the light-range face: a cap on black and a floor on the fill alpha. */
    t->gauss_self = 1.f; t->gauss_k = 1.f;
    t->pm_chan = 0.016f; t->pm_chan_l = 0.725f; t->pm_chan_n = 1.f; t->pm_mk = 0.f; t->pm_mk_l = 0.f;
    t->ad_lmax = 0.411f; t->ad_rel = 0.8665f; t->ad_w0 = 0.517f; t->ad_w = 1.212f; t->ad_span = 0.591f; t->ad_f0 = 0.272f; t->ad_f = 0.771f;
    t->native_highlight = 1.f;
    t->native_face = 0.f;   /* Diagnostic only: affine chroma has not passed the device no-regression gate. */
    t->ch_cap = 2.f;   /* lab 2 glass phase P (see fg_tuning): the largest gain the parity probe keeps (fit cases: 0.00 change at 2, +0.24 mean at 1) */
    t->ad_lmax_l = 1.f; t->ad_rel_l = 0.f; t->ad_lb0 = 0.485f; t->ad_bl = 0.106f; t->ad_lf0 = -0.052f; t->ad_fl = 0.780f;
    t->ad_lwmin = 0.95f;   /* lab 2 t125 (glass_cpu.h) */
    /* lab 2 t137 (glass_cpu.h): MEASURED Wikipedia's More menu platter (UIKit material black 0.5, white 1.03, fill white 0.4,
     * SDRHoldingToneWhite 0.97), 3x native, vs the iOS 26.5 sim: body 253.2 (light-range fit, no tone) -> 247.2 sd 3.1 (app's own
     * inputs + tone), sim 246.5 sd 3.1; the 48 pt toolbar button (black 0.8, the fit's own material) unchanged at 252.1. */
    t->tone_mode = 1.f; t->ad_lbmin = 0.6f;
}

/* lab 2 glass phase N: the face levels and fill of one material at backdrop luma L (see fg_tuning ad_*). Without the app's inputs
 * (pm = 0) the default is the regular glass of the scene's appearance as UIKit sets it (MEASURED, parity probe P lines): dark
 * black 0.1 / white 0.45 / black fill 0.25, light 0.85 / 1.03 / white fill 0.25; the fill is off for the fill-less bar material. */
void fg_material(const fg_shape *s, const fg_tuning *t, float L, float *black, float *white, float fill[4]) {
    float b, w, f[4];
    if (s->pm) { b = s->pm_black; w = s->pm_white; memcpy(f, s->pm_fill, sizeof(f)); }
    else if (s->style == 1) { b = 0.85f; w = 1.03f; f[0] = f[1] = f[2] = 1.f; f[3] = s->fill_alpha > 0 ? 0.25f : 0.f; }
    else { b = 0.10f; w = 0.45f; f[0] = f[1] = f[2] = 0.f; f[3] = s->fill_alpha > 0 ? 0.25f : 0.f; }
    float La = L < 0 ? 0 : L > t->ad_lmax ? t->ad_lmax : L;
    if (w < 0.75f) {   /* dark-range face */
        float wa = t->ad_rel * w + (1.f - t->ad_rel) * t->ad_w0 + t->ad_w * La; if (wa > w) w = wa;
        float bb = w - t->ad_span; if (bb > b) b = bb;
        float fa = t->ad_rel * f[3] + (1.f - t->ad_rel) * t->ad_f0 + t->ad_f * La; if (f[3] > 0.001f && fa > f[3]) f[3] = fa;
    } else if (b > t->ad_lbmin && w >= t->ad_lwmin) {   /* light-range face (lab 2 t125: of the regular light glass only) */
        La = L < 0 ? 0 : L > t->ad_lmax_l ? t->ad_lmax_l : L;
        float ba = t->ad_rel_l * b + (1.f - t->ad_rel_l) * t->ad_lb0 - t->ad_bl * La; if (ba < b) b = ba < 0 ? 0 : ba;
        float fa = t->ad_rel_l * f[3] + (1.f - t->ad_rel_l) * t->ad_lf0 + t->ad_fl * La; if (f[3] > 0.001f && fa > f[3]) f[3] = fa;
    }
    if (f[3] > 1) f[3] = 1;
    *black = b; *white = w; memcpy(fill, f, sizeof(f));
}

/* capsule (rounded rect, r = half the short side) signed distance and outward normal */
static inline float fg_capsule(float px, float py, float x, float y, float w, float h, float *nx, float *ny) {
    float hw = w * 0.5f, hh = h * 0.5f, r = hw < hh ? hw : hh;
    float cx = x + hw, cy = y + hh;
    float dx = px - cx, dy = py - cy;
    float ax = fabsf(dx) - (hw - r), ay = fabsf(dy) - (hh - r);
    float sx = dx < 0 ? -1.f : 1.f, sy = dy < 0 ? -1.f : 1.f;
    if (ax > 0 && ay > 0) {
        float l = sqrtf(ax * ax + ay * ay);
        *nx = sx * ax / l; *ny = sy * ay / l;
        return l - r;
    }
    if (ax > ay) { *nx = sx; *ny = 0; } else { *nx = 0; *ny = sy; }
    float m = ax > ay ? ax : ay;
    return (ax > 0 ? ax : (ay > 0 ? ay : m)) - r;
}

/* lab 2 phase I: rounded rectangle with per-corner radius (corner mask) and circular or continuous corners.
 * Continuous (CALayer cornerCurve "continuous"): UIKit's smooth corner leaves the straight edge 1.5287 r before the
 * corner and meets the 45 degree point 0.2915 r in from each edge (UIBezierPath continuous corner, as published by
 * PaintCode; a circular corner: 0.2929 r). Drawn as the p-norm corner |u|^p + |v|^p = R^p with R = 1.5287 r and
 * p = 3.276, which passes through that 45 degree point; its distance is the p-norm excess over the gradient length
 * (exact on the edges, within 2 % of R elsewhere in the corner). If 1.5287 r does not fit (r near half the short side,
 * a capsule) the corner is circular, as UIKit draws it. */
#define FG_CONT_K 1.52866483f
#define FG_CONT_P 3.276f
static inline float fg_rrect(float px, float py, float x, float y, float w, float h, const float rad[4], int cont,
                             float *nx, float *ny) {
    float hw = w * 0.5f, hh = h * 0.5f, m = hw < hh ? hw : hh;
    float cx = x + hw, cy = y + hh, dx = px - cx, dy = py - cy;
    float sx = dx < 0 ? -1.f : 1.f, sy = dy < 0 ? -1.f : 1.f;
    float r = rad[(dy < 0 ? 0 : 2) + (dx < 0 ? 0 : 1)];   /* this quadrant's corner */
    if (r < 0) r = 0;
    if (r > m) r = m;
    float R = r; int pn = 0;
    if (cont && r > 0 && r * FG_CONT_K <= m) { R = r * FG_CONT_K; pn = 1; }
    float ax = fabsf(dx) - (hw - R), ay = fabsf(dy) - (hh - R);
    if (ax > 0 && ay > 0 && R > 0) {
        if (!pn) {
            float l = sqrtf(ax * ax + ay * ay);
            *nx = sx * ax / l; *ny = sy * ay / l;
            return l - R;
        }
        float u = ax / R, v = ay / R, up = powf(u, FG_CONT_P), vp = powf(v, FG_CONT_P);
        float nrm = powf(up + vp, 1.f / FG_CONT_P);           /* |(u,v)|_p */
        float gx = powf(u / nrm, FG_CONT_P - 1.f), gy = powf(v / nrm, FG_CONT_P - 1.f), gl = sqrtf(gx * gx + gy * gy);
        *nx = sx * gx / gl; *ny = sy * gy / gl;
        return R * (nrm - 1.f) / gl;
    }
    if (ax > ay) { *nx = sx; *ny = 0; } else { *nx = 0; *ny = sy; }
    float mm = ax > ay ? ax : ay;
    if (ax > 0) return ax - R;
    if (ay > 0) return ay - R;
    return mm - R;
}

float fg_shape_sdf(const fg_shape *s, int i, float px, float py, float *nx, float *ny) {
    if (s->grid[i]) return fg_grid_sdf(s->grid[i], px, py, s->x[i], s->y[i], s->w[i], s->h[i], s->y_up, nx, ny);   /* np1 2a */
    if (s->cr[i][0] > 0 || s->cr[i][1] > 0 || s->cr[i][2] > 0 || s->cr[i][3] > 0)
        return fg_rrect(px, py, s->x[i], s->y[i], s->w[i], s->h[i], s->cr[i], s->ccont[i], nx, ny);
    return fg_capsule(px, py, s->x[i], s->y[i], s->w[i], s->h[i], nx, ny);
}

static inline void fg_put(uint8_t *p, const float *o, int ri, int bi);
static int fg_sdf_i;   /* index of the nearest shape of the last fg_sdf call */
static float fg_sdf(const fg_shape *s, float px, float py, float *nx, float *ny) {
    float best = 1e9f, bnx = 0, bny = 1; fg_sdf_i = 0;
    if (s->smooth > 0.5f && s->n > 1) {
        /* lab 2 glass phase M: GlassEffectContainer's merge, the polynomial smooth minimum of the shape SDFs over k = smoothness
         * (d = mix(b, a, h) - k h (1 - h), h = clamp(1/2 + (b - a) / 2k)); the normal is the same blend of the two normals. */
        float k = s->smooth, bd = 1e9f;
        for (int i = 0; i < s->n; i++) {
            float tx, ty, d = fg_shape_sdf(s, i, px, py, &tx, &ty);
            if (d < bd) { bd = d; fg_sdf_i = i; }
            if (i == 0) { best = d; bnx = tx; bny = ty; continue; }
            float hh = 0.5f + 0.5f * (best - d) / k; hh = hh < 0 ? 0 : hh > 1 ? 1 : hh;
            best = best * (1 - hh) + d * hh - k * hh * (1 - hh);
            bnx = bnx * (1 - hh) + tx * hh; bny = bny * (1 - hh) + ty * hh;
            float l = sqrtf(bnx * bnx + bny * bny); if (l > 1e-6f) { bnx /= l; bny /= l; } else { bnx = tx; bny = ty; }
        }
        *nx = bnx; *ny = bny;
        return best;
    }
    for (int i = 0; i < s->n; i++) {
        float tx, ty, d = fg_shape_sdf(s, i, px, py, &tx, &ty);
        if (d < best) { best = d; bnx = tx; bny = ty; fg_sdf_i = i; }
    }
    *nx = bnx; *ny = bny;
    return best;
}
float fg_union_sdf(const fg_shape *s, float px, float py, float *nx, float *ny) { return fg_sdf(s, px, py, nx, ny); }

void fg_tint_over(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh, const fg_shape *s, const float Mt[20], float opacity, fg_stats *stats) {
    double t0 = fg_ms();
    if (s->n <= 0 || opacity <= 0.f) return;
    float bx0 = 1e9f, by0 = 1e9f, bx1 = -1e9f, by1 = -1e9f;
    for (int i = 0; i < s->n; i++) {
        bx0 = fminf(bx0, s->x[i]); by0 = fminf(by0, s->y[i]); bx1 = fmaxf(bx1, s->x[i] + s->w[i]); by1 = fmaxf(by1, s->y[i] + s->h[i]);
    }
    int rx = (int)floorf(bx0) - 1, ry = (int)floorf(by0) - 1, rx1 = (int)ceilf(bx1) + 1, ry1 = (int)ceilf(by1) + 1;
    if (rx < dx0) rx = dx0; if (ry < dy0) ry = dy0; if (rx1 > dx0 + dw) rx1 = dx0 + dw; if (ry1 > dy0 + dh) ry1 = dy0 + dh;
    const int ri = s->bgra ? 2 : 0, bi = s->bgra ? 0 : 2;
    for (int y = ry; y < ry1; y++) {
        uint8_t *row = dst + (ptrdiff_t)(y - dy0) * stride + (ptrdiff_t)(rx - dx0) * 4;
        for (int x = rx; x < rx1; x++, row += 4) {
            float nx, ny, S = fg_sdf(s, x + 0.5f, y + 0.5f, &nx, &ny);
            float a = 0.5f - S; if (a <= 0) continue; if (a > 1) a = 1; a *= opacity;
            float A = row[3] * (1.f / 255); if (A <= 0) continue;
            float c[3] = {row[ri] / (255.f * A), row[1] / (255.f * A), row[bi] / (255.f * A)}, o[3];   /* un-premultiply */
            for (int k = 0; k < 3; k++) {
                float v = Mt[k * 5] * c[0] + Mt[k * 5 + 1] * c[1] + Mt[k * 5 + 2] * c[2] + Mt[k * 5 + 3] * A + Mt[k * 5 + 4];
                v = v < 0 ? 0 : v > 1 ? 1 : v;
                o[k] = (c[k] * (1 - a) + v * a) * A;
            }
            fg_put(row, o, ri, bi);
        }
    }
    if (stats) stats->shade_ms += fg_ms() - t0;
}

/* ---- per-geometry tables (SDF, normal), cached in a small global table keyed by geometry ---- */
/* Per geometry (+ tuning) tables. Everything in the shade loop that depends only on the shape and the tuning is
 * computed once here: SDF S, normal, sample displacement d (inner lens, edge or outer lens), coverage alpha, the
 * specular lobe add, the backdrop-coloured ring weight and the shadow multiplier. The per-frame loop then does
 * only bilinear taps and the face colour math (no transcendental calls). */
typedef struct { uint32_t key; int w, h; float *S, *nx, *ny, *d, *a, *rim, *ring, *shadow, *round; uint8_t *cls; } fg_geo;
#define FG_GEO_SLOTS 16
static fg_geo fg_geos[FG_GEO_SLOTS];
static unsigned fg_geo_next;

static uint32_t fg_hash32(const void *p, size_t n, uint32_t h) {
    const uint8_t *b = p;
    for (size_t i = 0; i < n; i++) { h ^= b[i]; h *= 16777619u; }
    return h;
}

/* lab 2 t128: the shadow's opacity, sigma and offset (destination pixels, y in destination rows) of one group */
static void fg_shadow_params(const fg_shape *s, const fg_tuning *t, float *A, float *sig, float *off) {
    float op = s->pm_shadow > 0 ? s->pm_shadow : t->shadow_opacity, r = s->pm_shadow_r > 0 ? s->pm_shadow_r : 24.f;
    *A = t->shadow_gain * powf(op, t->shadow_pow); *sig = r * t->shadow_sigk; if (*sig < 1.f) *sig = 1.f;
    *off = s->y_up ? -t->shadow_off_pt : t->shadow_off_pt;
}
static inline float fg_shadow_at(float so, float A, float sig) { return A * 0.5f * erfcf(so * (0.70710678f / sig)); }   /* darkening */
void fg_shadow_box(const fg_shape *s, const fg_tuning *t, float *x0, float *y0, float *x1, float *y1) {
    float bx0 = 1e9f, by0 = 1e9f, bx1 = -1e9f, by1 = -1e9f;
    for (int i = 0; i < s->n; i++) {
        bx0 = fminf(bx0, s->x[i]); by0 = fminf(by0, s->y[i]); bx1 = fmaxf(bx1, s->x[i] + s->w[i]); by1 = fmaxf(by1, s->y[i] + s->h[i]);
    }
    float m = 0.2f * s->hh;
    if (t->shadow_model >= 0.5f) {
        float A, sig, off; fg_shadow_params(s, t, &A, &sig, &off);
        float r = 2.4f * sig;   /* A 0.067: 0.14 levels left at 2.4 sigma */
        *x0 = bx0 - fmaxf(m, r); *x1 = bx1 + fmaxf(m, r);
        *y0 = by0 - fmaxf(m, r - fmaxf(off, 0.f) + fmaxf(-off, 0.f)); *y1 = by1 + fmaxf(m, r + fmaxf(off, 0.f));
    } else { *x0 = bx0 - m; *y0 = by0 - m; *x1 = bx1 + m; *y1 = by1 + m; }
}
int fg_shadow_soft_clip, fg_screen_w, fg_screen_h;
/* the current fg_render call's window edges that cut its shadow box (soft clip only): fade factor at a destination pixel */
static int fg_sc_on; static float fg_sc_x0, fg_sc_y0, fg_sc_x1, fg_sc_y1, fg_sc_w; static int fg_sc_cut[4];
static inline float fg_sc_fade(float px, float py) {
    float e = 1e9f;
    if (fg_sc_cut[0]) e = fminf(e, px - fg_sc_x0); if (fg_sc_cut[1]) e = fminf(e, py - fg_sc_y0);
    if (fg_sc_cut[2]) e = fminf(e, fg_sc_x1 - px); if (fg_sc_cut[3]) e = fminf(e, fg_sc_y1 - py);
    if (e >= fg_sc_w) return 1.f; if (e <= 0) return 0.f;
    float u = e / fg_sc_w; return u * u * (3.f - 2.f * u);
}
static fg_geo *fg_geometry(const fg_shape *s, const fg_tuning *t, int rx, int ry, int rw, int rh) {
    int q[4 + 4 * FG_MAX_SHAPES + 2 + 5 * FG_MAX_SHAPES];
    q[0] = rx; q[1] = ry; q[2] = rw; q[3] = rh;
    for (int i = 0; i < FG_MAX_SHAPES; i++) {
        q[4 + 4 * i] = i < s->n ? (int)lrintf(s->x[i] * 16) : 0; q[5 + 4 * i] = i < s->n ? (int)lrintf(s->y[i] * 16) : 0;
        q[6 + 4 * i] = i < s->n ? (int)lrintf(s->w[i] * 16) : 0; q[7 + 4 * i] = i < s->n ? (int)lrintf(s->h[i] * 16) : 0;
    }
    q[4 + 4 * FG_MAX_SHAPES] = s->y_up; q[5 + 4 * FG_MAX_SHAPES] = s->n;
    for (int i = 0; i < FG_MAX_SHAPES; i++) {   /* phase I: corner geometry */
        for (int c = 0; c < 4; c++) q[6 + 4 * FG_MAX_SHAPES + 5 * i + c] = i < s->n ? (int)lrintf(s->cr[i][c] * 16) : 0;
        q[10 + 4 * FG_MAX_SHAPES + 5 * i] = i < s->n ? s->ccont[i] : 0;
    }
    uint32_t key = fg_hash32(q, sizeof(q), fg_hash32(t, sizeof(*t), fg_hash32(&s->hh, sizeof(s->hh), fg_hash32(&s->smooth, sizeof(s->smooth), 2166136261u))));
    key = fg_hash32(&s->flat, sizeof(s->flat), fg_hash32(&s->highlight_curvature, sizeof(s->highlight_curvature), key));   /* glass-4 */
    key = fg_hash32(&s->highlight, sizeof(s->highlight), fg_hash32(s->lights, sizeof(s->lights), key));
    key = fg_hash32(&s->pm_shadow, sizeof(s->pm_shadow), fg_hash32(&s->pm_shadow_r, sizeof(s->pm_shadow_r), key));   /* lab 2 t128 */
    key = fg_hash32(&s->pm_in_amt, sizeof(s->pm_in_amt), fg_hash32(&s->pm_in_h, sizeof(s->pm_in_h), key));   /* glass-3 */
    for (int i = 0; i < s->n && i < FG_MAX_SHAPES; i++)   /* np1 2a: a grid shape's own distances */
        if (s->grid[i]) key = fg_hash32(&s->grid[i]->id, sizeof(s->grid[i]->id), key ^ (uint32_t)(i + 1));
    for (int i = 0; i < FG_GEO_SLOTS; i++) if (fg_geos[i].S && fg_geos[i].key == key && fg_geos[i].w == rw && fg_geos[i].h == rh) return &fg_geos[i];
    fg_geo *g = &fg_geos[fg_geo_next++ % FG_GEO_SLOTS];
    free(g->S); free(g->cls);
    size_t n = (size_t)rw * rh;
    g->S = malloc(n * 9 * sizeof(float)); g->cls = malloc(n);
    if (!g->S || !g->cls) { free(g->S); free(g->cls); g->S = NULL; g->cls = NULL; return NULL; }
    g->nx = g->S + n; g->ny = g->nx + n; g->d = g->ny + n; g->a = g->d + n;
    g->rim = g->a + n; g->ring = g->rim + n; g->shadow = g->ring + n; g->round = g->shadow + n;
    g->key = key; g->w = rw; g->h = rh;
    float off = s->y_up ? -8.f : 8.f; /* shadow 8 pt down on screen */
    float shA = 0, shS = 1; int sh_new = t->shadow_model >= 0.5f;
    if (sh_new) fg_shadow_params(s, t, &shA, &shS, &off);   /* lab 2 t128 */
    /* glass-3 (MEASURED, Backyard Birds' tab bar vs its pinned Mac golden, native 3x): the inner lens samples INWARD along the
     * normal by InnerRefractionAmount (-49.6 pt) x (1 - sqrt(1 - (1 - s / InnerRefractionHeight)^2)), s = depth inside the edge: a
     * circular bezel, the app's two inputs with nothing fitted. Over the lens band (s 4..75 px, CA glyphs, the selected pill and the
     * random art out) it mismatches 3.4 % of pixels (12/channel), against 18.2 % for the phase B lens (outward, 0.36 h, linear) and
     * 11.2 % for none; the profiles (1-t)^2..4, exp and a linear blend at RefractionOpacity 0.3 all fit worse. A steep inward
     * displacement flips the content near the edge: the "mirrored" card text in the Mac's top band is this, not a mirror. */
    float H = s->hh, band = s->pm_in_h > 0 ? s->pm_in_h : 0.25f * H;
    float inner = s->flat ? 0.f : t->inner_scale * (s->pm_in_amt != 0 ? s->pm_in_amt : -0.8f * H);
    float oband = 0.125f * H, outer = s->flat ? 0.f : t->outer_scale * 0.2f * H * 0.30f;
    const float key_a = 2.35619449f, fill_a = -0.78539816f; /* screen y-up: upper-left, lower-right */
    float sh2 = 2.f * 12.f * 12.f;
    /* lab 2 glass phase M (cost of morphs, where these tables are rebuilt every frame): the SDF pass first, so the shadow (the SDF
     * 8 px up the screen) is read from the table instead of a second evaluation (exact: the same function at a pixel centre) */
    int ioff = (int)lrintf(off);
    if (s->smooth > 0.5f && s->n > 1 && t->smooth_lattice >= 0.5f) {
        /* lab 2 glass phase M (morph cost): a smooth union is smooth, so it is evaluated exactly on the even lattice and wherever
         * |S| < 3 px (the AA edge and the rim), and interpolated (S and the normal, bilinear) elsewhere */
        for (int y = 0; y < rh; y += 2)
            for (int x = 0; x < rw; x += 2) {
                size_t i = (size_t)y * rw + x;
                g->S[i] = fg_sdf(s, rx + x + 0.5f, ry + y + 0.5f, &g->nx[i], &g->ny[i]);
                g->round[i] = fabsf(s->w[fg_sdf_i] - s->h[fg_sdf_i]) < 1.f ? 1.f : 0.f;
            }
        for (int y = 0; y < rh; y++)
            for (int x = 0; x < rw; x++) {
                if (!(y & 1) && !(x & 1)) continue;
                size_t i = (size_t)y * rw + x;
                int x0 = x & ~1, y0 = y & ~1, x1 = x0 + 2 < rw ? x0 + 2 : x0, y1 = y0 + 2 < rh ? y0 + 2 : y0;
                size_t a = (size_t)y0 * rw + x0, b = (size_t)y0 * rw + x1, cc = (size_t)y1 * rw + x0, d = (size_t)y1 * rw + x1;
                float fx = x1 > x0 ? (x - x0) * 0.5f : 0.f, fy = y1 > y0 ? (y - y0) * 0.5f : 0.f;
                float w00 = (1 - fx) * (1 - fy), w10 = fx * (1 - fy), w01 = (1 - fx) * fy, w11 = fx * fy;
                float S = g->S[a] * w00 + g->S[b] * w10 + g->S[cc] * w01 + g->S[d] * w11;
                if (fabsf(S) < 3.f + 1.5f || fabsf(g->S[a] - g->S[d]) > 6.f) {
                    g->S[i] = fg_sdf(s, rx + x + 0.5f, ry + y + 0.5f, &g->nx[i], &g->ny[i]);
                    g->round[i] = fabsf(s->w[fg_sdf_i] - s->h[fg_sdf_i]) < 1.f ? 1.f : 0.f;
                    continue;
                }
                float nx = g->nx[a] * w00 + g->nx[b] * w10 + g->nx[cc] * w01 + g->nx[d] * w11;
                float ny = g->ny[a] * w00 + g->ny[b] * w10 + g->ny[cc] * w01 + g->ny[d] * w11, l = sqrtf(nx * nx + ny * ny);
                g->S[i] = S; g->nx[i] = l > 1e-6f ? nx / l : 0.f; g->ny[i] = l > 1e-6f ? ny / l : 1.f; g->round[i] = g->round[a];
            }
    } else
    for (int y = 0; y < rh; y++)
        for (int x = 0; x < rw; x++) {
            size_t i = (size_t)y * rw + x;
            g->S[i] = fg_sdf(s, rx + x + 0.5f, ry + y + 0.5f, &g->nx[i], &g->ny[i]);
            g->round[i] = s->n > 1 && fabsf(s->w[fg_sdf_i] - s->h[fg_sdf_i]) < 1.f ? 1.f : 0.f;
        }
    for (int y = 0; y < rh; y++)
        for (int x = 0; x < rw; x++) {
            size_t i = (size_t)y * rw + x;
            float px = rx + x + 0.5f, py = ry + y + 0.5f, a, b;
            float S = g->S[i];
            float d = 0, al = 0, rim = 0, ring = 0, shadow = 1;
            if (S < 0.5f) {
                float tt = -S / band; if (tt < 0) tt = 0; if (tt > 1) tt = 1;
                float u = 1.f - tt; d = inner * (1.f - sqrtf(1.f - u * u));
                al = 0.5f - S; if (al > 1) al = 1; if (al < 0) al = 0;
                if (s->highlight && t->native_highlight >= 0.5f) {
                    /* Phase Q: equations decoded from 23F77 QuartzCore's sdf_key_fill_highlight shader.
                     * Radial curvature and derivative AA, cosine spread, then the amount's rational response.
                     * Unit-distance gradients make fwidth = |nx| + |ny|. No fitted rim parameters. */
                    float weights[2] = {0, 0};
                    float p = -S, fw = fmaxf(fabsf(g->nx[i]) + fabsf(g->ny[i]), 1e-4f);
                    for (int j = 0; j < 2; j++) {
                        const fg_highlight *h = &s->lights[j];
                        float height = h->height * h->height_scale + h->height_offset;
                        float spread = h->spread * h->spread_scale + h->spread_offset;
                        if (height <= 0 || spread <= 0 || h->amount <= 0 || p > height + fw * 0.5f) continue;
                        float ny = s->y_up ? -g->ny[i] : g->ny[i];
                        float dot = g->nx[i] * cosf(h->angle) - ny * sinf(h->angle), cutoff = cosf(spread);
                        float angular = fminf(1.f, fmaxf(0.f, (dot - cutoff) / fmaxf(1.f - cutoff, 1e-6f)));
                        float u = fminf(1.f, fmaxf(0.f, p / height));
                        float radial = (u < 1.f ? 1.f : 0.f) * (1.f - s->highlight_curvature) + (1.f - u) * s->highlight_curvature;
                        radial *= fminf(1.f, fmaxf(0.f, p / fw + 0.5f)) * fminf(1.f, fmaxf(0.f, (height - p) / fw + 0.5f));
                        float v = radial * angular;
                        weights[j] = v / fmaxf(1.f + (1.f - v) * (1.f / h->amount - 2.f), 1e-6f) * h->color[3];
                    }
                    rim = weights[0]; ring = weights[1];
                } else if (S > -t->rim_band_pt) {
                    float wr = 1.f + S / t->rim_band_pt; if (wr > 1) wr = 1; if (wr < 0) wr = 0;
                    float ny = g->ny[i], th = atan2f(s->y_up ? ny : -ny, g->nx[i]), lobe = 0;
                    const float ang[2] = {key_a, fill_a};
                    for (int j = 0; j < 2; j++) {
                        float dd = th - ang[j];
                        while (dd > 3.14159265f) dd -= 6.2831853f;
                        while (dd < -3.14159265f) dd += 6.2831853f;
                        if (fabsf(dd) < 0.78539816f) { float cs = cosf(2.f * dd); lobe += cs * cs; }
                    }
                    rim = t->rim_intensity * lobe * wr;
                    ring = t->rim_color_mix * wr * wr;
                }
            } else if (S < oband) {
                float f = 1.f - S / oband; d = outer * f * f;
            }
            if (S > 0) {
                int ys = y - ioff; float so;
                if (ys >= 0 && ys < rh && (float)ioff == off) so = g->S[(size_t)ys * rw + x];
                else so = fg_sdf(s, px, py - off, &a, &b);
                if (sh_new) shadow = 1.f - fg_shadow_at(so, shA, shS);   /* lab 2 t128: no region fade, fg_shadow_ring continues it */
                else {
                if (so < 0) so = 0;
                shadow = 1.f - t->shadow_opacity * expf(-so * so / sh2);
                /* lab 2 glass phase N: the region is only the shape grown by 0.2h, while the shadow (sigma 12 pt, 8 pt down) reaches
                 * further; cut at the region edge it drew a visible square around small glass on a bright backdrop (MEASURED: MapProbe's
                 * 44 pt plates over a white map, 6 % step). The shadow now fades out over the outer 0.2h of the region. */
                float ed = fminf(fminf((float)x, (float)y), fminf((float)(rw - 1 - x), (float)(rh - 1 - y))), fade = 0.2f * H;
                if (fade > 0.f && ed < fade) { float u = ed / fade; shadow = 1.f - (1.f - shadow) * u * u * (3.f - 2.f * u); }
                }
            }
            g->d[i] = d; g->a[i] = al; g->rim[i] = rim; g->ring[i] = ring; g->shadow[i] = shadow;
            /* phase L pixel class (the fast panel path): 0 untouched (outside, no refraction or shadow), 1 interior (face grid
             * at the pixel), 2 lens band (face grid at the refracted position), 3 rim / AA edge and 4 outside with
             * refraction (full path), 5 outside with the shadow only */
            if (S < 0.5f) g->cls[i] = (rim == 0.f && ring == 0.f && al >= 1.f) ? (d != 0.f ? 2 : 1) : 3;
            else g->cls[i] = d > 0.f ? 4 : (shadow != 1.f ? 5 : 0);   /* 5: outside, the shadow only */
        }
    return g;
}

/* ---- 3-pass box blur on float4 pixels (running sums); radius per pass from the target sigma ---- */
static void fg_box_pass(float *dst, const float *src, int w, int h, int r, int horiz) {
    int len = horiz ? w : h, lines = horiz ? h : w;
    ptrdiff_t step = horiz ? 4 : (ptrdiff_t)w * 4, lstep = horiz ? (ptrdiff_t)w * 4 : 4;
    float inv = 1.f / (2 * r + 1);
    for (int l = 0; l < lines; l++) {
        const float *s = src + l * lstep; float *d = dst + l * lstep;
#if defined(__aarch64__)
        float32x4_t acc = vmulq_n_f32(vld1q_f32(s), (float)(r + 1));
        for (int i = 1; i <= r; i++) acc = vaddq_f32(acc, vld1q_f32(s + (i < len ? i : len - 1) * step));
        for (int i = 0; i < len; i++) {
            vst1q_f32(d + i * step, vmulq_n_f32(acc, inv));
            int a = i + r + 1; if (a > len - 1) a = len - 1;
            int b = i - r; if (b < 0) b = 0;
            acc = vaddq_f32(acc, vsubq_f32(vld1q_f32(s + a * step), vld1q_f32(s + b * step)));
        }
#else
        float acc[4];
        for (int c = 0; c < 4; c++) acc[c] = s[c] * (r + 1);
        for (int i = 1; i <= r; i++) for (int c = 0; c < 4; c++) acc[c] += s[(i < len ? i : len - 1) * step + c];
        for (int i = 0; i < len; i++) {
            for (int c = 0; c < 4; c++) d[i * step + c] = acc[c] * inv;
            int a = i + r + 1; if (a > len - 1) a = len - 1;
            int b = i - r; if (b < 0) b = 0;
            for (int c = 0; c < 4; c++) acc[c] += s[a * step + c] - s[b * step + c];
        }
#endif
    }
}

static void fg_blur(float *img, float *tmp, int w, int h, float sigma) {
    if (sigma <= 0.05f) return;
    /* three boxes approximating a gaussian (Kovesi): ideal width sqrt(12 sigma^2 / 3 + 1) */
    float wi = sqrtf(12.f * sigma * sigma / 3.f + 1.f);
    int wl = (int)floorf(wi); if (wl % 2 == 0) wl--;
    int wu = wl + 2;
    float mi = (12.f * sigma * sigma - 3 * wl * wl - 4 * 3 * wl - 3 * 3) / (-4.f * wl - 4);
    int m = (int)lrintf(mi);
    for (int p = 0; p < 3; p++) {
        int r = ((p < m ? wl : wu) - 1) / 2;
        if (r < 1) continue;
        fg_box_pass(tmp, img, w, h, r, 1);
        fg_box_pass(img, tmp, w, h, r, 0);
    }
}

static inline void fg_bilinear(const float *img, int w, int h, float u, float v, float out[4]) {
    if (u < 0) u = 0; if (v < 0) v = 0;
    if (u > w - 1) u = (float)(w - 1); if (v > h - 1) v = (float)(h - 1);
    int x0 = (int)u, y0 = (int)v, x1 = x0 + 1 < w ? x0 + 1 : x0, y1 = y0 + 1 < h ? y0 + 1 : y0;
    float fx = u - x0, fy = v - y0;
    const float *a = img + ((size_t)y0 * w + x0) * 4, *b = img + ((size_t)y0 * w + x1) * 4;
    const float *c = img + ((size_t)y1 * w + x0) * 4, *d = img + ((size_t)y1 * w + x1) * 4;
#if defined(__aarch64__)
    float32x4_t top = vmlaq_n_f32(vmulq_n_f32(vld1q_f32(a), 1 - fx), vld1q_f32(b), fx);
    float32x4_t bot = vmlaq_n_f32(vmulq_n_f32(vld1q_f32(c), 1 - fx), vld1q_f32(d), fx);
    vst1q_f32(out, vmlaq_n_f32(vmulq_n_f32(top, 1 - fy), bot, fy));
#else
    for (int k = 0; k < 4; k++) {
        float t = a[k] * (1 - fx) + b[k] * fx, bt = c[k] * (1 - fx) + d[k] * fx;
        out[k] = t * (1 - fy) + bt * fy;
    }
#endif
}

/* ---- the blur under a glass ----
 * READ in QuartzCore 23F77 (GlassBackgroundFilter::render +0xccc24, compute_variable_blur_parameters +0x5de6c, and the glass_background and
 * variable_blur_downsample functions of its Metal library). It is not one Gaussian: the captured backdrop is halved again and again, every
 * level by the same 13 taps, and a pixel reads between two levels:
 *     radius = 1.6 x BlurRadius x (px per point of the capture) x opacity,   level = log2(radius < 2 ? 1 + radius / 2 : radius)
 * The opacity goes in a straight line from BlurOpacity0 at BlurDistance0 (half the shape's height inside, 1) to BlurOpacity1 at BlurDistance1
 * (1 pt inside the edge, 0.5), so a panel is about twice as soft in its middle as along its edge.
 * MEASURED on the Mac's pictures of a permission alert and of a menu in two apps, 3x, over the same page without the panel, with a
 * free colour matrix: this rule leaves 1.0 and 0.26 of 255, the best single Gaussian 1.16 and 0.28, the 4.124 x BlurRadius used here until
 * now 3.9 and 0.63. */
#define FG_LEVELS 7
#define FG_TAP_0 0.10546875f          /* the texel itself; 1 and 2 texels along an axis; 1 along both (the library's half floats) */
#define FG_TAP_1 0.0902099609375f
#define FG_TAP_2 0.05633544921875f
#define FG_TAP_11 0.0770874023437500f
#define FG_TAPS_VAR (8.f * FG_TAP_2 + 4.f * FG_TAP_11 + 2.f * FG_TAP_1)
static float *fg_mip[FG_LEVELS]; static int fg_mip_w[FG_LEVELS], fg_mip_h[FG_LEVELS];
static float *fg_mip_mem, *fg_wide; static size_t fg_mip_cap, fg_wide_cap;

/* the variance along an axis of what a read of level i holds, in texels of level 0: that one's own average, the halvings and the bilinear read */
static float fg_level_var(int i) {
    float q = (float)(1 << (2 * i));
    return 1.f / 12.f + (q - 1.f) / 3.f * (0.25f + 4.f * FG_TAPS_VAR) + q / 6.f;
}
/* the level a pixel reads. radius: BlurRadius x opacity x blur_k, in pixels; cell: texels a pixel of Core Animation's capture; own: of ours.
 * Where the two differ (its capture is a quarter or half of 3 px a point, ours half of the picture that is drawn) the level of the same
 * width is taken, so a glass is as soft in a 1x frame as in a 3x picture. */
static float fg_blur_level(float radius, float cell, float own) {
    float r = radius * cell, l = log2f(r < 2.f ? 1.f + r * 0.5f : r);
    if (!(l > 0.f)) l = 0.f;
    if (l > FG_LEVELS - 1) l = FG_LEVELS - 1;
    if (fabsf(cell - own) < 1e-3f * own) return l;
    int i = l < FG_LEVELS - 2 ? (int)l : FG_LEVELS - 2;
    float v0 = fg_level_var(i), v = (v0 + (fg_level_var(i + 1) - v0) * (l - i)) * (own * own) / (cell * cell);
    for (i = 0; i < FG_LEVELS - 2 && v > fg_level_var(i + 1);) i++;
    v0 = fg_level_var(i); l = (v - v0) / (fg_level_var(i + 1) - v0);
    return i + (l < 0.f ? 0.f : l > 1.f ? 1.f : l);
}
/* one level from the one before: 2x2 average into tmp, then the 13 taps (texels of the new level; the edge repeats) */
static void fg_halve(const float *src, int w, int h, float *dst, float *tmp, int dw, int dh) {
    for (int y = 0; y < dh; y++) {
        const float *a = src + (size_t)(2 * y) * w * 4, *b = 2 * y + 1 < h ? a + (size_t)w * 4 : a; float *o = tmp + (size_t)y * dw * 4;
        for (int x = 0; x < dw; x++) {
            int p = 8 * x, q = 2 * x + 1 < w ? p + 4 : p;
            for (int c = 0; c < 4; c++) o[4 * x + c] = 0.25f * (a[p + c] + a[q + c] + b[p + c] + b[q + c]);
        }
    }
    for (int y = 0; y < dh; y++) {
        const float *r[5]; float *o = dst + (size_t)y * dw * 4;
        for (int k = -2; k <= 2; k++) { int yy = y + k < 0 ? 0 : y + k > dh - 1 ? dh - 1 : y + k; r[k + 2] = tmp + (size_t)yy * dw * 4; }
        for (int x = 0; x < dw; x++) {
            int m2 = 4 * (x > 1 ? x - 2 : 0), m1 = 4 * (x > 0 ? x - 1 : 0), p1 = 4 * (x + 1 < dw ? x + 1 : dw - 1), p2 = 4 * (x + 2 < dw ? x + 2 : dw - 1), i = 4 * x;
            for (int c = 0; c < 4; c++)
                o[i + c] = FG_TAP_0 * r[2][i + c] + FG_TAP_1 * (r[2][m1 + c] + r[2][p1 + c] + r[1][i + c] + r[3][i + c]) +
                           FG_TAP_2 * (r[2][m2 + c] + r[2][p2 + c] + r[0][i + c] + r[4][i + c]) +
                           FG_TAP_11 * (r[1][m1 + c] + r[1][p1 + c] + r[3][m1 + c] + r[3][p1 + c]);
        }
    }
}
/* levels 0 .. n of the downsample; the memory is kept */
static int fg_blur_levels(float *small, int w, int h, int n) {
    size_t need = 0; int lw = w, lh = h;
    for (int i = 1; i <= n; i++) { lw = (lw + 1) / 2; lh = (lh + 1) / 2; need += (size_t)lw * lh * 4; }
    size_t first = (size_t)((w + 1) / 2) * ((h + 1) / 2) * 4;   /* the averages, before the taps */
    if (need + first > fg_mip_cap) { free(fg_mip_mem); fg_mip_mem = malloc((need + first) * sizeof(float)); fg_mip_cap = fg_mip_mem ? need + first : 0; }
    if (need && !fg_mip_cap) return 0;
    fg_mip[0] = small; fg_mip_w[0] = w; fg_mip_h[0] = h;
    float *at = fg_mip_mem ? fg_mip_mem + first : NULL;
    for (int i = 1; i <= n; i++) {
        fg_mip_w[i] = (fg_mip_w[i - 1] + 1) / 2; fg_mip_h[i] = (fg_mip_h[i - 1] + 1) / 2; fg_mip[i] = at;
        fg_halve(fg_mip[i - 1], fg_mip_w[i - 1], fg_mip_h[i - 1], at, fg_mip_mem, fg_mip_w[i], fg_mip_h[i]);
        at += (size_t)fg_mip_w[i] * fg_mip_h[i] * 4;
    }
    return 1;
}
/* what level l holds at (u, v), a place on grid `from` (0 the downsample, 1 half of it) in texels, their centres at .5 */
static inline void fg_level_read(float l, int from, float u, float v, float out[4]) {
    int i = (int)l; float f = l - i, k = 1.f / (float)(1 << (i - from));
    fg_bilinear(fg_mip[i], fg_mip_w[i], fg_mip_h[i], u * k - 0.5f, v * k - 0.5f, out);
    if (f <= 0.f) return;
    float b[4]; k *= 0.5f;
    fg_bilinear(fg_mip[i + 1], fg_mip_w[i + 1], fg_mip_h[i + 1], u * k - 0.5f, v * k - 0.5f, b);
    for (int c = 0; c < 4; c++) out[c] += (b[c] - out[c]) * f;
}

/* ---- the soft picture that iOS 27 lays into a glass (fg_shape pm_fill_*) ----
 * READ in QuartzCore 24B8117 (GlassBackgroundFilter::render +0xf2a74 and the glass_background functions of its Metal library): its radius goes by
 * the rule of fg_blur_level, but it is the same all over the glass and is read twice, a quarter of the level in texels to the upper left and to the
 * lower right. The two shares of the lighter and the darker one are taken down together when they come to more than 1. */
typedef struct { float level, off, light, dark, norm; } fg_fillp;
static float fg_share(float v) { return v > 0.f ? v < 1.f ? v : 1.f : 0.f; }
static int fg_fill_of(const fg_shape *s, const fg_tuning *t, float cell, fg_fillp *f) {
    memset(f, 0, sizeof(*f));
    if (!s->pm) return 0;
    f->light = fg_share(s->pm_fill_light); f->dark = fg_share(s->pm_fill_dark); f->norm = fg_share(s->pm_fill_norm);
    float both = f->light + f->dark; if (both > 1.f) { f->light /= both; f->dark /= both; }
    if (!(both > 0.f || f->norm > 0.f)) return 0;
    const float r = t->blur_k * fmaxf(0.f, s->pm_fill_blur);
    f->level = fg_blur_level(r, cell, 0.5f);
    f->off = 0.25f * fg_blur_level(r, cell, cell) * 0.5f / cell;   /* its own level, texels of its capture -> of the 0.5 grid */
    return 1;
}
static float *fg_soft; static size_t fg_soft_cap;
static const float *fg_fill_grid(const fg_fillp *f, int from, int gw, int gh) {
    size_t n = (size_t)gw * gh * 4;
    if (n > fg_soft_cap) { free(fg_soft); fg_soft = malloc(n * sizeof(float)); fg_soft_cap = fg_soft ? n : 0; }
    if (!fg_soft_cap) return NULL;
    const float d = from ? 0.5f * f->off : f->off;
    for (int y = 0; y < gh; y++) for (int x = 0; x < gw; x++) {
        float a[4], b[4], *o = fg_soft + ((size_t)y * gw + x) * 4;
        fg_level_read(f->level, from, x + 0.5f - d, y + 0.5f - d, a); fg_level_read(f->level, from, x + 0.5f + d, y + 0.5f + d, b);
        for (int c = 0; c < 4; c++) o[c] = 0.5f * (a[c] + b[c]);
    }
    return fg_soft;
}
static inline void fg_fill_in(const fg_fillp *f, const float *soft, float *c) {
    for (int k = 0; k < 3; k++) {
        float v = f->light * fmaxf(c[k], soft[k]) + f->dark * fminf(c[k], soft[k]) + (1.f - f->light - f->dark) * c[k];
        c[k] = v + (soft[k] - v) * f->norm;
    }
}

/* ---- the dark line along the edge of a glass of iOS 27 (fg_shape pm_ring_*) ----
 * READ in the glass_background functions of QuartzCore 24B8117: with d the distance to the (moved) edge, negative inside, what a Gaussian leaves of
 * the band from the edge to its width inwards, by the shader's own polynomial for the tail. */
typedef struct { float op, inv, width, off, out, in, far; } fg_ringp;
static int fg_ring_of(const fg_shape *s, fg_ringp *r) {
    memset(r, 0, sizeof(*r));
    if (!s->pm || !(s->pm_ring_op > 0.f) || !(s->pm_ring_width > 0.f)) return 0;
    const float blur = fmaxf(s->pm_ring_blur, 1e-6f), tail = 2.f * 1.41422f * blur;   /* the polynomial ends at 2 */
    r->op = s->pm_ring_op; r->inv = 0.7071f / blur; r->width = s->pm_ring_width; r->off = s->y_up ? -s->pm_ring_off : s->pm_ring_off;
    r->out = 1.f - fg_share(s->pm_ring_mask); r->in = -(r->width + tail) - fabsf(r->off); r->far = tail + fabsf(r->off);
    return 1;
}
static inline float fg_tail(float v) {
    v = v > -2.f ? v < 2.f ? v : 2.f : -2.f; const float q = v * v;
    return (((0.00295448f * q - 0.0344543f) * q + 0.168213f) * q - 0.560547f) * v + 0.5f;
}
/* the share of black at column X, row Y of the distances S (w x h) */
static inline float fg_ring_at(const fg_ringp *r, const float *S, int w, int h, int x, int y) {
    float d = S[(size_t)y * w + x];
    if (d <= r->in || d >= r->far) return 0.f;
    if (r->off != 0.f) {
        float v = y - r->off; v = v > 0.f ? v < h - 1 ? v : (float)(h - 1) : 0.f;
        int y0 = (int)v, y1 = y0 + 1 < h ? y0 + 1 : y0;
        const float a = S[(size_t)y0 * w + x]; d = a + (S[(size_t)y1 * w + x] - a) * (v - y0);
    }
    const float a = fg_tail(d * r->inv) - fg_tail((d + r->width) * r->inv);
    return r->op * fg_share(a);
}
static inline void fg_ring_px(uint8_t *p, float a) { for (int k = 0; k < 3; k++) p[k] = (uint8_t)(p[k] * (1.f - a) + 0.5f); }

/* phase L: bilinear tap of an 8-bit region (ri/bi channel order) as floats in RGB order, 0..1 */
static inline void fg_bilinear_u8(const uint8_t *img, int w, int h, float u, float v, int ri, int bi, float out[4]) {
    if (u < 0) u = 0; if (v < 0) v = 0;
    if (u > w - 1) u = (float)(w - 1); if (v > h - 1) v = (float)(h - 1);
    int x0 = (int)u, y0 = (int)v, x1 = x0 + 1 < w ? x0 + 1 : x0, y1 = y0 + 1 < h ? y0 + 1 : y0;
    float fx = u - x0, fy = v - y0, w00 = (1 - fx) * (1 - fy) * (1.f / 255), w10 = fx * (1 - fy) * (1.f / 255), w01 = (1 - fx) * fy * (1.f / 255), w11 = fx * fy * (1.f / 255);
    const uint8_t *a = img + ((size_t)y0 * w + x0) * 4, *b = img + ((size_t)y0 * w + x1) * 4, *c = img + ((size_t)y1 * w + x0) * 4, *d = img + ((size_t)y1 * w + x1) * 4;
    out[0] = a[ri] * w00 + b[ri] * w10 + c[ri] * w01 + d[ri] * w11;
    out[1] = a[1] * w00 + b[1] * w10 + c[1] * w01 + d[1] * w11;
    out[2] = a[bi] * w00 + b[bi] * w10 + c[bi] * w01 + d[bi] * w11;
    out[3] = a[3] * w00 + b[3] * w10 + c[3] * w01 + d[3] * w11;
}
/* phase L: 2x2 box downsample of an 8-bit region into float RGBA (RGB order); returns the luma sum */
static double fg_down_u8(const uint8_t *src, ptrdiff_t sst, int rw, int rh, int ri, int bi, float *small, int sw, int sh) {
    double ysum = 0;
    for (int y = 0; y < sh; y++) {
        const uint8_t *r0 = src + (ptrdiff_t)(2 * y) * sst, *r1 = 2 * y + 1 < rh ? r0 + sst : r0;
        float *o = small + (size_t)y * sw * 4; float ry = 2 * y + 1 < rh ? 1.f : 0.f;
        int x = 0;
#if defined(__aarch64__)
        if (2 * y + 1 < rh) {   /* two output pixels (four source pixels, 2 rows) per step, channels to RGB order by a table lookup */
            static const uint8_t tb_bgra[16] = {2, 1, 0, 3, 6, 5, 4, 7, 10, 9, 8, 11, 14, 13, 12, 15}, tb_rgba[16] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15};
            uint8x16_t tb = vld1q_u8(ri == 2 ? tb_bgra : tb_rgba);
            float32x4_t yw = {0.2126f, 0.7152f, 0.0722f, 0.f}, yacc = vdupq_n_f32(0.f);
            const float k = 1.f / (4.f * 255.f);
            for (; 2 * x + 3 < rw && x + 1 < sw; x += 2) {
                uint8x16_t a = vqtbl1q_u8(vld1q_u8(r0 + 8 * x), tb), b = vqtbl1q_u8(vld1q_u8(r1 + 8 * x), tb);
                uint16x8_t lo = vaddl_u8(vget_low_u8(a), vget_low_u8(b)), hi = vaddl_u8(vget_high_u8(a), vget_high_u8(b));
                uint16x4_t s0 = vadd_u16(vget_low_u16(lo), vget_high_u16(lo)), s1 = vadd_u16(vget_low_u16(hi), vget_high_u16(hi));
                float32x4_t f0 = vmulq_n_f32(vcvtq_f32_u32(vmovl_u16(s0)), k), f1 = vmulq_n_f32(vcvtq_f32_u32(vmovl_u16(s1)), k);
                vst1q_f32(o, f0); vst1q_f32(o + 4, f1); o += 8;
                yacc = vfmaq_f32(yacc, vaddq_f32(f0, f1), yw);
            }
            ysum += vaddvq_f32(yacc);
        }
#endif
        for (; x < sw; x++) {
            int x1 = 2 * x + 1 < rw ? 2 * x + 1 : 2 * x; const uint8_t *a = r0 + 8 * x, *b = r0 + 4 * x1, *cc = r1 + 8 * x, *d = r1 + 4 * x1;
            float k = 1.f / (255.f * (x1 > 2 * x ? 2.f : 1.f) * (1.f + ry)), kx = x1 > 2 * x ? 1.f : 0.f;
            o[0] = (a[ri] + kx * b[ri] + ry * (cc[ri] + kx * d[ri])) * k; o[1] = (a[1] + kx * b[1] + ry * (cc[1] + kx * d[1])) * k;
            o[2] = (a[bi] + kx * b[bi] + ry * (cc[bi] + kx * d[bi])) * k; o[3] = (a[3] + kx * b[3] + ry * (cc[3] + kx * d[3])) * k;
            ysum += 0.2126f * o[0] + 0.7152f * o[1] + 0.0722f * o[2]; o += 4;
        }
    }
    return ysum;
}

/* the glass face of one blurred backdrop colour, in place (lab 2 glass phase N: one model, spec 3.3): saturation, then levels on
 * the luma with the chroma following it (rgb x Y'/Y, UIKit's luma model), then the fill colour at its alpha; optionally the
 * group's SDF-layer matrix M mixed over it at pm_mk */
typedef struct { float sat, black, ws, mk, chan, ch_cap, native_face; float A[3][4]; float fill[4]; float tone, clampv, tmode, dim; } fg_facep;
static inline void fg_face(const fg_facep *f, float *c, int round) {
    (void)round;
    if (f->dim > 0.f) {   /* pm_max_luma; READ in the glass_background functions of QuartzCore 24B8117: how much is left falls with the brightness */
        float y = 0.2126f * c[0] + 0.7152f * c[1] + 0.0722f * c[2], left = fminf(1.f, fmaxf(0.f, 1.f - y * f->dim)), sat = 1.f + 0.3f * (1.f - left);
        for (int k = 0; k < 3; k++) c[k] = left * (y + sat * (c[k] - y));
    }
    float L = 0.2126f * c[0] + 0.7152f * c[1] + 0.0722f * c[2];
    float r = L > 1e-4f ? (f->black + f->ws * L) / L : 0.f;
    /* lab 2 glass phase P: the same face written as luma + chroma gain, v = (black + ws L) + g (cs - L), g = r (1 - chan) + ws chan
     * (exactly the phase N expression); g is capped at ch_cap, which bounds how far the lift amplifies the backdrop chroma over a
     * near-black backdrop (Y'/Y about 3 there); luma is unchanged, and bright backdrops (g < ch_cap) are unaffected */
    float g = r * (1.f - f->chan) + f->ws * f->chan;
    if (f->ch_cap > 0.f && g > f->ch_cap) g = f->ch_cap;
    /* Phase Q: CA::ColorMatrix::set_ycc_composite applies levels to Y and saturation to Cb/Cr independently.
     * The native glass_background shader applies that affine matrix directly. Y'/Y is not a chroma gain. */
    const int kept = f->native_face >= 0.5f || f->chan < 0.f;   /* pm_chan_n */
    if (kept) g = 1.f;
    float vl = f->black + f->ws * L;
    for (int k = 0; k < 3; k++) {
        float cs = L + f->sat * (c[k] - L);
        float v = kept || L > 1e-4f ? vl + g * (cs - L) : f->black * (1.f - f->chan) + (f->black + f->ws * cs) * f->chan;
        v = v * (1.f - f->fill[3]) + f->fill[k] * f->fill[3];
        if (f->tmode > 0.5f && f->tone > 0.f && f->tone < 1.f) {   /* lab 2 t137: SDR holding tone (glass_cpu.h tone_mode) */
            if (f->tmode < 1.5f) v *= f->tone;
            else if (v > f->tone && f->clampv > f->tone) v = f->tone + (v - f->tone) * (1.f - f->tone) / (f->clampv - f->tone);
        }
        c[k] = v < 0 ? 0 : v > 1 ? 1 : v;
    }
    if (f->mk > 0) {
        float c0 = c[0], c1 = c[1], c2 = c[2];
        for (int k = 0; k < 3; k++) {
            float v = f->A[k][0] * c0 + f->A[k][1] * c1 + f->A[k][2] * c2 + f->A[k][3];
            v = v < 0 ? 0 : (v > 1 ? 1 : v);
            c[k] = c[k] * (1.f - f->mk) + v * f->mk;
        }
    }
}
static inline void fg_put(uint8_t *p, const float *o, int ri, int bi) {
    int v;
    v = (int)(o[0] * 255.f + 0.5f); p[ri] = (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v);
    v = (int)(o[1] * 255.f + 0.5f); p[1] = (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v);
    v = (int)(o[2] * 255.f + 0.5f); p[bi] = (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v);
}

/* scratch buffers (single render thread) */
static uint8_t *fg_snap; static size_t fg_snap_cap;
static float *fg_face_g, *fg_vrow, *fg_hfx; static int *fg_hx0; static size_t fg_face_cap, fg_vrow_cap, fg_hx_cap;
static float *fg_sharp, *fg_small, *fg_tmp;
static size_t fg_sharp_cap, fg_small_cap;
fg_xray *fg_xray_req;   /* SHOWCASE-1 x-ray, see glass_cpu.h; NULL in ordinary frames */

int fg_cpu_freeze;   /* lab 4 L4-0086, see the luma adaptation below */
int64_t fg_cpu_luma_bucket = -1;   /* lab 3 v185, see the luma adaptation below */
int fg_cpu_luma_log;
uint64_t fg_cpu_luma_dev_ns;
static int fg_luma_logged;
/* lab 3 v185 (MEASURED Pocketdex frame-step motion takes: the tab-bar glass fade started at k34, k41 or k45 across takes, with no
 * app layer change in k22-89): the measurement was due 250 ms after the previous one, so its phase came from the slot's first
 * draw (launch history). In grid mode it is due at the first render in each new device-time bucket the caller names (15 vsyncs,
 * 250 ms, so the live cadence is unchanged), the same step in every take. */
static int fg_luma_due(const fg_state *st, uint64_t now_ns) {
    if (!st->used) return 1;
    if (fg_cpu_luma_bucket < 0) return now_ns - st->last_luma_ns >= 250000000ull;
    return fg_cpu_luma_bucket != st->luma_bucket;
}
/* lab 2 t128: the shadow outside the capture region (rx, ry, rw, rh): fg_shadow_box clipped to the destination, minus the region.
 * The darkening is tabulated per pixel (two SDF evaluations each) and rebuilt only when the shapes move relative to the box, the box
 * or region changes or the shadow inputs change; each call multiplies the destination's colour by it (premultiplied: alpha kept, as
 * the in-region shadow). Every call starts from a freshly rendered backdrop (the region's own pass relies on the same), so the
 * multiply never accumulates. */
static void fg_shadow_ring(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh, const fg_shape *s, const fg_tuning *t,
                           fg_state *st, int rx, int ry, int rw, int rh) {
    if (t->shadow_model < 0.5f) return;
    float fx0, fy0, fx1, fy1; fg_shadow_box(s, t, &fx0, &fy0, &fx1, &fy1);
    int bx = (int)floorf(fx0), by = (int)floorf(fy0), bx1 = (int)ceilf(fx1), by1 = (int)ceilf(fy1);
    if (bx < dx0) bx = dx0; if (by < dy0) by = dy0; if (bx1 > dx0 + dw) bx1 = dx0 + dw; if (by1 > dy0 + dh) by1 = dy0 + dh;
    int bw = bx1 - bx, bh = by1 - by;
    if (bw <= 0 || bh <= 0) return;
    if (bx >= rx && by >= ry && bx1 <= rx + rw && by1 <= ry + rh) return;   /* the region covers it all */
    float A, sig, off; fg_shadow_params(s, t, &A, &sig, &off);
    /* key: the shapes relative to the box (1/4 px), the shadow inputs, the soft-clip window relative to the box */
    fg_shape rel = *s; memset(rel.x, 0, sizeof(rel.x)); memset(rel.y, 0, sizeof(rel.y));
    for (int q = 0; q < s->n; q++) { rel.x[q] = roundf((s->x[q] - bx) * 4.f) / 4.f; rel.y[q] = roundf((s->y[q] - by) * 4.f) / 4.f; }
    float kv[12] = {A, sig, off, (float)fg_sc_on, fg_sc_x0 - bx, fg_sc_y0 - by, fg_sc_x1 - bx, fg_sc_y1 - by, fg_sc_w,
                    (float)(fg_sc_cut[0] | fg_sc_cut[1] << 1 | fg_sc_cut[2] << 2 | fg_sc_cut[3] << 3), 0, 0};
    uint32_t key = fg_hash32(kv, sizeof(kv), fg_hash32(&rel, sizeof(rel), 2166136261u));
    size_t n = (size_t)bw * bh;
    if (!st->ring || key != st->ring_key || st->ring_w != bw || st->ring_h != bh || st->ring_rx - st->ring_x != rx - bx ||
        st->ring_ry - st->ring_y != ry - by || st->ring_rw != rw || st->ring_rh != rh) {
        if (n > st->ring_cap) { free(st->ring); st->ring = malloc(n * sizeof(uint16_t)); st->ring_cap = st->ring ? n : 0; }
        if (!st->ring) return;
        for (int y = 0; y < bh; y++)
            for (int x = 0; x < bw; x++) {
                int X = bx + x, Y = by + y; uint16_t v = 0;
                if (!(X >= rx && X < rx + rw && Y >= ry && Y < ry + rh)) {
                    float a, b, px = X + 0.5f, py = Y + 0.5f;
                    if (fg_sdf(s, px, py, &a, &b) > 0.f) {
                        float dk = fg_shadow_at(fg_sdf(s, px, py - off, &a, &b), A, sig);
                        if (fg_sc_on) dk *= fg_sc_fade(px, py);
                        v = (uint16_t)(dk * 65535.f + 0.5f);
                    }
                }
                st->ring[(size_t)y * bw + x] = v;
            }
        st->ring_key = key;
    }
    st->ring_x = bx; st->ring_y = by; st->ring_w = bw; st->ring_h = bh; st->ring_rx = rx; st->ring_ry = ry; st->ring_rw = rw; st->ring_rh = rh;
    for (int y = 0; y < bh; y++) {
        const uint16_t *r = st->ring + (size_t)y * bw; uint8_t *row = dst + (ptrdiff_t)(by + y - dy0) * stride + (ptrdiff_t)(bx - dx0) * 4;
        for (int x = 0; x < bw; x++) {
            if (!r[x]) continue;
            uint32_t k = 65535u - r[x]; uint8_t *p = row + x * 4;
            p[0] = (uint8_t)((p[0] * k + 32767u) / 65535u); p[1] = (uint8_t)((p[1] * k + 32767u) / 65535u); p[2] = (uint8_t)((p[2] * k + 32767u) / 65535u);
        }
    }
}

float fg_pxpt = 1.f;
/* lab 2 t129: the shape and the tuning in destination pixels at fg_pxpt px per point. Everything fg_render reads in points (geometry,
 * h, corner radii, smoothness, blur and shadow radii, the highlight's height, the rim, sharp and half-resolution bands, the shadow
 * offset) is multiplied; the AA ramps stay one destination pixel wide, so at 3x the rim is three times as sharp. */
static void fg_scale_inputs(const fg_shape *s, const fg_tuning *t, float k, fg_shape *so, fg_tuning *to) {
    *so = *s; *to = *t;
    for (int i = 0; i < s->n; i++) {
        so->x[i] *= k; so->y[i] *= k; so->w[i] *= k; so->h[i] *= k;
        for (int c = 0; c < 4; c++) if (so->cr[i][c] > 0) so->cr[i][c] *= k;
    }
    so->capx *= k; so->capy *= k; so->capw *= k; so->caph *= k;
    so->hh *= k; so->smooth *= k; so->pm_in_amt *= k; so->pm_in_h *= k;
    if (so->pm_blur > 0) so->pm_blur *= k;
    so->pm_fill_blur *= k; so->pm_ring_blur *= k; so->pm_ring_width *= k; so->pm_ring_off *= k;
    so->pm_bd0 *= k; so->pm_bd1 *= k;
    so->pm_shadow_r = (s->pm_shadow_r > 0 ? s->pm_shadow_r : 24.f) * k;
    for (int j = 0; j < 2; j++) { so->lights[j].height *= k; so->lights[j].height_offset *= k; }
    to->rim_band_pt *= k; to->half_band_pt *= k; to->shadow_off_pt *= k;
}
/* parityfix-B r15 (see fg_shape.cap): the region-local pixel range of the group's backdrop rect, the shapes' union included. Backdrop
 * taps and the blur's source read inside it; the pixels the glass leaves to the backdrop (the lens's outer ring, the shadow) are
 * still the capture as it was. Whole region when no rect is known. A tap past the rect reads it mirrored at its edge (a Metal
 * mirrored_repeat sampler; clamped past twice the rect): MEASURED Backyard Birds, the Mac's tab bar shows the card below its top
 * edge upside down in its top 9 pt, where the edge pixel (the white page above the card) drew a flat (245,245,245) band. */
static int fg_cap_lx, fg_cap_hx, fg_cap_ly, fg_cap_hy;
static void fg_capture_rect(const fg_shape *s, int rx, int ry, int rw, int rh) {
    fg_cap_lx = 0; fg_cap_hx = rw; fg_cap_ly = 0; fg_cap_hy = rh;
    if (!s->cap) return;
    float bx0 = s->capx, by0 = s->capy, bx1 = s->capx + s->capw, by1 = s->capy + s->caph;
    for (int i = 0; i < s->n; i++) {
        bx0 = fminf(bx0, s->x[i]); by0 = fminf(by0, s->y[i]); bx1 = fmaxf(bx1, s->x[i] + s->w[i]); by1 = fmaxf(by1, s->y[i] + s->h[i]);
    }
    int lx = (int)floorf(bx0 + 0.5f) - rx, hx = (int)floorf(bx1 + 0.5f) - rx, ly = (int)floorf(by0 + 0.5f) - ry, hy = (int)floorf(by1 + 0.5f) - ry;
    if (hx <= lx || hy <= ly || hx <= 0 || hy <= 0 || lx >= rw || ly >= rh) return;   /* does not meet the region: leave it whole */
    fg_cap_lx = lx < 0 ? 0 : lx; fg_cap_ly = ly < 0 ? 0 : ly; fg_cap_hx = hx > rw ? rw : hx; fg_cap_hy = hy > rh ? rh : hy;
}
static inline float fg_cap_mirror(float u, int lo, int hi) {   /* pixel-index coordinates: the edge lies half a pixel past lo and hi - 1 */
    if (u < lo) u = 2.f * lo - 1.f - u; else if (u > hi - 1) u = 2.f * hi - 1.f - u;
    return u < lo ? (float)lo : u > hi - 1 ? (float)(hi - 1) : u;
}
static inline float fg_cap_u(float u) { return fg_cap_mirror(u, fg_cap_lx, fg_cap_hx); }
static inline float fg_cap_v(float v) { return fg_cap_mirror(v, fg_cap_ly, fg_cap_hy); }

void fg_render(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh,
               const fg_shape *s, const fg_tuning *t, fg_state *st, uint64_t now_ns, fg_stats *stats) {
    double t0 = fg_ms();
    if (stats) memset(stats, 0, sizeof(*stats));
    fg_xray *xr = fg_xray_req;
    if (s->n <= 0 || s->hh <= 1) return;
    const float kpt = fg_pxpt >= 0.2f && fg_pxpt <= 4.f && fabsf(fg_pxpt - 1.f) > 0.01f ? fg_pxpt : 1.f;
    fg_shape s_px; fg_tuning t_px;
    if (kpt != 1.f) { fg_scale_inputs(s, t, kpt, &s_px, &t_px); s = &s_px; t = &t_px; }
    float bx0 = 1e9f, by0 = 1e9f, bx1 = -1e9f, by1 = -1e9f;
    for (int i = 0; i < s->n; i++) {
        if (s->x[i] < bx0) bx0 = s->x[i]; if (s->y[i] < by0) by0 = s->y[i];
        if (s->x[i] + s->w[i] > bx1) bx1 = s->x[i] + s->w[i]; if (s->y[i] + s->h[i] > by1) by1 = s->y[i] + s->h[i];
    }
    float m = 0.2f * s->hh;
    int rx = (int)floorf(bx0 - m), ry = (int)floorf(by0 - m), rx1 = (int)ceilf(bx1 + m), ry1 = (int)ceilf(by1 + m);
    if (rx < dx0) rx = dx0; if (ry < dy0) ry = dy0; if (rx1 > dx0 + dw) rx1 = dx0 + dw; if (ry1 > dy0 + dh) ry1 = dy0 + dh;
    int rw = rx1 - rx, rh = ry1 - ry;
    if (rw < 2 || rh < 2) return;
    fg_capture_rect(s, rx, ry, rw, rh);
    if (stats) stats->region_px = rw * rh;
    {   /* lab 2 t128: which window edges cut the shadow (soft clip: a window into a larger output) */
        float sx0, sy0, sx1, sy1; fg_shadow_box(s, t, &sx0, &sy0, &sx1, &sy1);
        fg_sc_cut[0] = sx0 < dx0 && dx0 > 0; fg_sc_cut[1] = sy0 < dy0 && dy0 > 0;
        fg_sc_cut[2] = sx1 > dx0 + dw && !(fg_screen_w > 0 && dx0 + dw >= fg_screen_w); fg_sc_cut[3] = sy1 > dy0 + dh && !(fg_screen_h > 0 && dy0 + dh >= fg_screen_h);
        fg_sc_on = fg_shadow_soft_clip && t->shadow_model >= 0.5f && (fg_sc_cut[0] | fg_sc_cut[1] | fg_sc_cut[2] | fg_sc_cut[3]);
        fg_sc_x0 = dx0; fg_sc_y0 = dy0; fg_sc_x1 = dx0 + dw; fg_sc_y1 = dy0 + dh; fg_sc_w = 0.2f * s->hh;
    }
    const int ri = s->bgra ? 2 : 0, bi = s->bgra ? 0 : 2;

    /* 1 capture: sharp float copy and a 2x2 downsample; hash and luma */
    size_t n = (size_t)rw * rh;
    /* phase L cost: a panel (one rounded-rectangle shape whose short side is above h: sheets, menus) is large; geometry only */
    int panel = s->n == 1 && (s->cr[0][0] > 0 || s->cr[0][1] > 0 || s->cr[0][2] > 0 || s->cr[0][3] > 0) &&
                (s->w[0] < s->h[0] ? s->w[0] : s->h[0]) > s->hh + 4;   /* phase I: sheets, menus */
    /* phase L cost: large panels take the fast path (u8 snapshot, 4-lane hash, face grid; see the shade loop) */
    int fast = t->half_res >= 0.5f && panel && n >= 20000;
    int sw = (rw + 1) / 2, sh = (rh + 1) / 2;
    size_t ns = (size_t)sw * sh;
    if (ns * 4 > fg_small_cap) {
        free(fg_small); free(fg_tmp);
        fg_small = malloc(ns * 4 * sizeof(float)); fg_tmp = malloc(ns * 4 * sizeof(float));
        fg_small_cap = (fg_small && fg_tmp) ? ns * 4 : 0;
    }
    if (fast && n * 4 > fg_snap_cap) { free(fg_snap); fg_snap = malloc(n * 4); fg_snap_cap = fg_snap ? n * 4 : 0; }
    if (fast && !fg_snap_cap) fast = 0;
    if (!fast && n * 4 > fg_sharp_cap) { free(fg_sharp); fg_sharp = malloc(n * 4 * sizeof(float)); fg_sharp_cap = fg_sharp ? n * 4 : 0; }
    if ((!fast && !fg_sharp_cap) || !fg_small_cap) return;
    uint64_t hash = 1469598103934665603ull;
    double ysum = 0; int have_small = 0;
    const uint8_t *reg = dst + (ptrdiff_t)(ry - dy0) * stride + (ptrdiff_t)(rx - dx0) * 4;
    if (fast) {   /* one pass: the snapshot row, then its hash from L1 */
        for (int y = 0; y < rh; y++) {
            memcpy(fg_snap + (size_t)y * rw * 4, reg + (ptrdiff_t)y * stride, (size_t)rw * 4);
            const uint32_t *row = (const uint32_t *)(fg_snap + (size_t)y * rw * 4);
            uint64_t h0 = 0, h1 = 0, h2 = 0, h3 = 0; int x = 0;
            for (; x + 3 < rw; x += 4) { h0 = h0 * 31 + row[x]; h1 = h1 * 31 + row[x + 1]; h2 = h2 * 31 + row[x + 2]; h3 = h3 * 31 + row[x + 3]; }
            for (; x < rw; x++) h0 = h0 * 31 + row[x];
            hash = (hash ^ (h0 ^ (h1 * 0x9e3779b97f4a7c15ull) ^ (h2 * 0xc2b2ae3d27d4eb4full) ^ (h3 * 0x165667b19e3779f9ull))) * 1099511628211ull;
        }
        if (fg_luma_due(st, now_ns)) { ysum = fg_down_u8(fg_snap, (ptrdiff_t)rw * 4, rw, rh, ri, bi, fg_small, sw, sh); have_small = 1; }
    } else {
    for (int y = 0; y < rh; y++) {
        const uint8_t *row = dst + (ptrdiff_t)(ry - dy0 + y) * stride + (ptrdiff_t)(rx - dx0) * 4;
        float *o = fg_sharp + (size_t)y * rw * 4;
        uint64_t rs = 0;
        for (int x = 0; x < rw; x++) {
            o[x * 4 + 0] = row[x * 4 + ri] * (1.f / 255); o[x * 4 + 1] = row[x * 4 + 1] * (1.f / 255);
            o[x * 4 + 2] = row[x * 4 + bi] * (1.f / 255); o[x * 4 + 3] = row[x * 4 + 3] * (1.f / 255);
            rs = rs * 31 + ((const uint32_t *)row)[x];
        }
        hash = (hash ^ rs) * 1099511628211ull;
    }
    for (int y = 0; y < sh; y++)
        for (int x = 0; x < sw; x++) {
            float acc[4] = {0, 0, 0, 0}; int k = 0;
            for (int j = 0; j < 2; j++) for (int i = 0; i < 2; i++) {
                int xx = 2 * x + i, yy = 2 * y + j;
                if (xx >= rw || yy >= rh) continue;
                xx = (int)fg_cap_u((float)xx); yy = (int)fg_cap_v((float)yy);
                const float *p = fg_sharp + ((size_t)yy * rw + xx) * 4;
                acc[0] += p[0]; acc[1] += p[1]; acc[2] += p[2]; acc[3] += p[3]; k++;
            }
            float *o = fg_small + ((size_t)y * sw + x) * 4;
            for (int c = 0; c < 4; c++) o[c] = acc[c] / k;
            ysum += 0.2126f * o[0] + 0.7152f * o[1] + 0.0722f * o[2];
        }
    have_small = 1;
    }
    double t1 = fg_ms();
    if (xr && (size_t)xr->rw * xr->rh < n) xr = NULL;   /* the caller sized the planes for a smaller region */
    if (xr) {
        xr->rx = rx; xr->ry = ry; xr->rw = rw; xr->rh = rh; xr->fast = fast;
        for (size_t i = 0; i < n; i++) {
            if (fast) { const uint8_t *q = fg_snap + i * 4; xr->backdrop[i * 4] = q[ri] * (1.f / 255); xr->backdrop[i * 4 + 1] = q[1] * (1.f / 255); xr->backdrop[i * 4 + 2] = q[bi] * (1.f / 255); xr->backdrop[i * 4 + 3] = q[3] * (1.f / 255); }
            else memcpy(xr->backdrop + i * 4, fg_sharp + i * 4, 4 * sizeof(float));
        }
    }

    /* 4 luma adaptation: measure at 4 Hz, quantize to 1/31 (floor), ease over 250 ms.
     * lab 3 0185: a new quantized level becomes the target only when two consecutive measurements agree (250 ms
     * persistence). A backdrop whose mean luma sits on a 1/31 boundary (MEASURED an RN app home, l3-352/l3-356 dumps:
     * L 0.0323 <-> 0.0645 on an unchanged screen) otherwise flips the whole face by one level at 4 Hz. */
    float Y = (float)(ysum / ns);
    if (fg_cpu_freeze && st->used) goto luma_done;   /* lab 4 L4-0086: a same-frame comparison render holds the state */
    if (fg_luma_due(st, now_ns)) {
        float q = floorf(31.f * Y) / 31.f;
        st->last_luma_ns = now_ns;
        st->luma_bucket = fg_cpu_luma_bucket;
        if (!st->used) { st->L_target = q; st->L_pending = q; st->L_cur = q; st->last_ease_ns = now_ns; }
        else if (q == st->L_target || q == st->L_pending) { st->L_target = q; st->L_pending = q; }
        else st->L_pending = q;
        if (fg_cpu_luma_log && fg_luma_logged < 2000) {
            fg_luma_logged++;
            fprintf(stderr, "frostline-glass-luma st=%p bucket=%lld dev_ns=%llu now_ns=%llu Y=%.4f q=%.4f target=%.4f pending=%.4f cur=%.4f\n",
                    (void *)st, (long long)fg_cpu_luma_bucket, (unsigned long long)fg_cpu_luma_dev_ns, (unsigned long long)now_ns,
                    Y, q, st->L_target, st->L_pending, st->L_cur);
        }
    }
    float dt = st->used ? (now_ns - st->last_ease_ns) / 1e9f : 1.f;
    st->last_ease_ns = now_ns;
    float stepL = dt / 0.25f * 0.45f;
    if (st->L_cur < st->L_target) { st->L_cur += stepL; if (st->L_cur > st->L_target) st->L_cur = st->L_target; }
    else if (st->L_cur > st->L_target) { st->L_cur -= stepL; if (st->L_cur < st->L_target) st->L_cur = st->L_target; }
    st->used = 1;
luma_done:;
    float black, white, fillc[4];
    fg_material(s, t, st->L_cur, &black, &white, fillc);   /* lab 2 glass phase N: the app's own inputs, adapted to the backdrop luma */

    /* 8 reuse: same backdrop, geometry and face state -> cached tile */
    uint32_t key = fg_hash32(s, sizeof(*s), fg_hash32(t, sizeof(*t), 2166136261u));
    uint64_t full = hash ^ ((uint64_t)key << 32) ^ (uint64_t)(uint32_t)lrintf(st->L_cur * 1e6f);
    if (!xr && st->cache && st->last_hash == full && st->cache_w == rw && st->cache_h == rh && st->cache_x == rx && st->cache_y == ry) {
        for (int y = 0; y < rh; y++)
            memcpy(dst + (ptrdiff_t)(ry - dy0 + y) * stride + (ptrdiff_t)(rx - dx0) * 4, st->cache + (size_t)y * rw * 4, (size_t)rw * 4);
        fg_shadow_ring(dst, stride, dx0, dy0, dw, dh, s, t, st, rx, ry, rw, rh);   /* lab 2 t128 */
        if (stats) { stats->reused = 1; stats->capture_ms = fg_ms() - t0; }
        return;
    }

    if (fast) {   /* the snapshot holds the region as it was (the shade loop writes in place); the 0.5 grid if the luma did not need it */
        if (!have_small) fg_down_u8(fg_snap, (ptrdiff_t)rw * 4, rw, rh, ri, bi, fg_small, sw, sh);
        t1 = fg_ms();
    }
    float br = s->pm ? s->pm_blur : 0.027f * s->hh, refr = s->pm ? s->pm_refr : 0.3f;
    float b_in = s->pm ? s->pm_black : s->style == 1 ? 0.85f : 0.10f, w_in = s->pm ? s->pm_white : s->style == 1 ? 1.03f : 0.45f;
    int range = w_in < 0.75f ? 0 : b_in > 0.4f ? 1 : 2;   /* the face's range (see fg_material): 0 dark, 1 light, 2 neutral */
    /* glass-3: the inner lens is the material's full amount at any RefractionOpacity above 0 (MEASURED Birds, 0.3: blending the lens in at
     * 0.3 / 0.6 / 0.8 / 1 mismatches 10.1 / 8.0 / 3.8 / 3.4 % of the band); 0 (.clear, INFERRED as in phase N) has none */
    fg_tuning trf = *t; if (!(refr > 0.f)) trf.inner_scale = 0.f; t = &trf;
    /* phase I: the geometry tables cover the shape's whole (unclipped) region in coordinates relative to it, quantized to
     * 1/4 px, so a panel that moves (a sheet sliding in, clipped by the screen edge) reuses its tables instead of
     * rebuilding them every frame (MEASURED offline, 386x350 sheet at h 80: 8.9-11.2 ms with a rebuild, 2.9-3.2 ms with
     * cached tables). Mostly-offscreen shapes keep tables over the clipped region only. */
    int fx0 = (int)floorf(bx0 - m), fy0 = (int)floorf(by0 - m);
    int fw = (int)ceilf(bx1 - bx0 + 2 * m) + 1, fh = (int)ceilf(by1 - by0 + 2 * m) + 1;   /* independent of the sub-pixel phase */
    if (fx0 > rx) fx0 = rx; if (fy0 > ry) fy0 = ry;
    if (fx0 + fw < rx + rw) fw = rx + rw - fx0; if (fy0 + fh < ry + rh) fh = ry + rh - fy0;
    if ((double)fw * fh > 400000.0) { fx0 = rx; fy0 = ry; fw = rw; fh = rh; }   /* > ~14 MB of tables: clipped region only */
    fg_shape rel = *s;
    for (int q = 0; q < s->n; q++) {
        rel.x[q] = roundf((s->x[q] - fx0) * 4.f) / 4.f; rel.y[q] = roundf((s->y[q] - fy0) * 4.f) / 4.f;
        rel.w[q] = roundf(s->w[q] * 4.f) / 4.f; rel.h[q] = roundf(s->h[q] * 4.f) / 4.f;
    }
    fg_geo *g = fg_geometry(&rel, t, 0, 0, fw, fh);
    if (!g) return;
    const int gox = rx - fx0, goy = ry - fy0;
    double tg = fg_ms();
    /* 2 blur (fg_blur_level). The width follows the depth of the place that is read, so it is worked into one picture here, on the 0.5 grid or,
     * for a large panel that is nowhere sharper than the next level, on that one's (phase L cost), and the lens reads that picture. */
    const float cell = (s->pm && s->pm_cell > 0 ? s->pm_cell : 0.75f) / kpt;   /* 0.75: a quarter of 3 px a point, what UIKit gives most glass */
    const int said = s->pm && s->pm_bd1 > s->pm_bd0;
    const float d0 = said ? s->pm_bd0 : -0.5f * s->hh, d1 = said ? s->pm_bd1 : -kpt, o0 = said ? s->pm_bo0 : 1.f, o1 = said ? s->pm_bo1 : 0.5f;
    enum { FG_RAMP = 32 }; float ramp[FG_RAMP + 1], lmin = FG_LEVELS, lmax = 0;
    for (int i = 0; i <= FG_RAMP; i++) {
        ramp[i] = fg_blur_level(t->blur_k * br * (o0 + (o1 - o0) * i / FG_RAMP), cell, 0.5f);
        lmin = fminf(lmin, ramp[i]); lmax = fmaxf(lmax, ramp[i]);
    }
    fg_fillp fill; const int filled = fg_fill_of(s, t, cell, &fill);
    if (filled) lmax = fmaxf(lmax, fill.level);
    const int from = fast && lmin >= 0.75f;
    if (from) { lmax = fmaxf(lmax, 1.f); fill.level = fmaxf(fill.level, 1.f); for (int i = 0; i <= FG_RAMP; i++) ramp[i] = fmaxf(ramp[i], 1.f); }
    if (!fg_blur_levels(fg_small, sw, sh, (int)ceilf(lmax))) return;
    const int gw = fg_mip_w[from], gh = fg_mip_h[from]; const float gs = from ? 0.25f : 0.5f;
    if ((size_t)gw * gh * 4 > fg_wide_cap) { free(fg_wide); fg_wide = malloc((size_t)gw * gh * 4 * sizeof(float)); fg_wide_cap = fg_wide ? (size_t)gw * gh * 4 : 0; }
    if (!fg_wide_cap) return;
    for (int y = 0; y < gh; y++) {
        int py = (int)((y + 0.5f) / gs); if (py > rh - 1) py = rh - 1;
        const float *S = g->S + (size_t)(py + goy) * fw + gox;
        for (int x = 0; x < gw; x++) {
            int px = (int)((x + 0.5f) / gs); if (px > rw - 1) px = rw - 1;
            float q = (S[px] - d0) / (d1 - d0) * FG_RAMP; q = q > 0.f ? q < FG_RAMP ? q : FG_RAMP : 0.f;
            int i = q < FG_RAMP ? (int)q : FG_RAMP - 1;
            fg_level_read(ramp[i] + (ramp[i + 1] - ramp[i]) * (q - i), from, x + 0.5f, y + 0.5f, fg_wide + ((size_t)y * gw + x) * 4);
        }
    }
    const float *G = fg_wide, *B = filled ? fg_fill_grid(&fill, from, gw, gh) : NULL;
    if (filled && !B) return;
    double t2 = fg_ms();
    if (xr) {
        xr->gw = gw; xr->gh = gh; xr->gs = gs; xr->sigma = sqrtf(fg_level_var((int)lmax)) / 0.5f; xr->L = st->L_cur; xr->black = black; xr->white = white;
        memcpy(xr->fill, fillc, sizeof(xr->fill)); xr->sat = s->pm ? s->pm_sat : s->saturation; xr->refr_op = refr;
        if (xr->blur && (size_t)gw * gh <= (size_t)((xr->rw + 1) / 2) * ((xr->rh + 1) / 2)) memcpy(xr->blur, G, (size_t)gw * gh * 4 * sizeof(float));
    }

    /* 3-7 shade */
    fg_facep fp; memset(&fp, 0, sizeof(fp));
    fp.sat = s->pm ? s->pm_sat : s->saturation; fp.black = black; fp.ws = white - black; memcpy(fp.fill, fillc, sizeof(fp.fill));
    fp.mk = s->sdfm && range != 2 ? (range == 1 ? t->pm_mk_l : t->pm_mk) : 0.f; fp.chan = range == 1 ? t->pm_chan_l : range == 2 ? t->pm_chan_n : t->pm_chan; fp.ch_cap = t->ch_cap; fp.native_face = t->native_face;
    /* lab 2 t137: the holding tone of materials the light-range fit does not cover (that fit, to the sim's output, already holds it) */
    if (s->pm && !(range == 1 && b_in > t->ad_lbmin && w_in >= t->ad_lwmin)) { fp.tone = s->pm_tone; fp.clampv = s->pm_clamp; fp.tmode = t->tone_mode; }
    if (s->pm && s->pm_max_luma > 0.f && s->pm_max_luma < 1.f) fp.dim = 1.f - s->pm_max_luma;
    fg_ringp line; const int lined = fg_ring_of(s, &line);
#define FG_LINE(x) fg_ring_at(&line, g->S, fw, fh, (x) + gox, y + goy)
    for (int k = 0; k < 3; k++) for (int j = 0; j < 4; j++) fp.A[k][j] = j < 3 ? s->M[k * 5 + j] : s->M[k * 5 + 3] + s->M[k * 5 + 4];
    float outer = s->flat ? 0.f : t->outer_scale * 0.2f * s->hh * 0.30f;
    if (xr) xr->outer_px = outer;
    if (st->cache_cap < n * 4) { free(st->cache); st->cache = malloc(n * 4); st->cache_cap = st->cache ? n * 4 : 0; }
    if (fast) {   /* the face grid F = face(G), and the interior's horizontal taps */
        size_t ng = (size_t)gw * gh * 4;
        if (ng > fg_face_cap) { free(fg_face_g); fg_face_g = malloc(ng * sizeof(float)); fg_face_cap = fg_face_g ? ng : 0; }
        if ((size_t)(gw + 1) * 4 > fg_vrow_cap) { free(fg_vrow); fg_vrow = malloc((size_t)(gw + 1) * 4 * sizeof(float)); fg_vrow_cap = fg_vrow ? (size_t)(gw + 1) * 4 : 0; }
        if ((size_t)rw > fg_hx_cap) { free(fg_hx0); free(fg_hfx); fg_hx0 = malloc(rw * sizeof(int)); fg_hfx = malloc(rw * sizeof(float)); fg_hx_cap = fg_hx0 && fg_hfx ? (size_t)rw : 0; }
        if (!fg_face_cap || !fg_vrow_cap || !fg_hx_cap) return;   /* out of memory: the backdrop stays plain this frame */
    }
    if (fast) {
        for (size_t i = 0; i < (size_t)gw * gh; i++) { float *o = fg_face_g + i * 4; memcpy(o, G + i * 4, 4 * sizeof(float)); if (B) fg_fill_in(&fill, B + i * 4, o); fg_face(&fp, o, 0); }
        for (int x = 0; x < rw; x++) {
            float u = (x + 0.5f) * gs - 0.5f; if (u < 0) u = 0; if (u > gw - 1) u = (float)(gw - 1);
            fg_hx0[x] = (int)u; fg_hfx[x] = u - (int)u;
        }
    }
    for (int y = 0; y < rh; y++) {
        uint8_t *row = dst + (ptrdiff_t)(ry - dy0 + y) * stride + (ptrdiff_t)(rx - dx0) * 4;
        int vrow_y = 0;
        for (int x = 0; x < rw; x++) {
            size_t i = (size_t)y * rw + x, gi = (size_t)(y + goy) * fw + (x + gox);
            if (fast) {
                uint8_t cl = g->cls[gi];
                if (lined && line.out > 0.f && (cl == 0 || cl == 5)) { float a = FG_LINE(x) * line.out; if (a > 0.f) fg_ring_px(row + x * 4, a); }
                if (cl == 0) continue;   /* the backdrop, unchanged */
                if (cl == 1) {
                    if (!vrow_y) {   /* this row's vertical interpolation of the face grid (+1 column for the right tap) */
                        float v = (y + 0.5f) * gs - 0.5f; if (v < 0) v = 0; if (v > gh - 1) v = (float)(gh - 1);
                        int j0 = (int)v, j1 = j0 + 1 < gh ? j0 + 1 : j0; float fy = v - j0;
                        const float *r0 = fg_face_g + (size_t)j0 * gw * 4, *r1 = fg_face_g + (size_t)j1 * gw * 4;
                        /* stored in the destination's byte order (r at ri, b at bi), scaled to 0..255 */
                        for (int k = 0; k < gw; k++) {
                            const float *p0 = r0 + k * 4, *p1 = r1 + k * 4; float *o = fg_vrow + k * 4;
                            o[ri] = (p0[0] + (p1[0] - p0[0]) * fy) * 255.f; o[1] = (p0[1] + (p1[1] - p0[1]) * fy) * 255.f;
                            o[bi] = (p0[2] + (p1[2] - p0[2]) * fy) * 255.f; o[3] = 0.f;
                        }
                        memcpy(fg_vrow + gw * 4, fg_vrow + (gw - 1) * 4, 4 * sizeof(float));
                        vrow_y = 1;
                    }
                    /* the whole run of interior pixels in this row */
                    const uint8_t *cr = g->cls + gi; int xe = x;
                    while (xe < rw && cr[xe - x] == 1) xe++;
                    for (int xx = x; xx < xe; xx++) {
                        const float *a0 = fg_vrow + fg_hx0[xx] * 4; float fx = fg_hfx[xx];
                        uint32_t *pp = (uint32_t *)(row + xx * 4);
#if defined(__aarch64__)
                        float32x4_t va = vld1q_f32(a0), vb = vld1q_f32(a0 + 4);
                        uint32x4_t vu = vcvtnq_u32_f32(vfmaq_n_f32(va, vsubq_f32(vb, va), fx));
                        uint16x4_t v16 = vqmovn_u32(vu); uint8x8_t v8 = vqmovn_u16(vcombine_u16(v16, v16));
                        uint32_t px = vget_lane_u32(vreinterpret_u32_u8(v8), 0);
                        *pp = (px & 0x00ffffffu) | (*pp & 0xff000000u);
#else
                        uint8_t *p = (uint8_t *)pp;
                        for (int k = 0; k < 3; k++) { int v = (int)(a0[k] + (a0[4 + k] - a0[k]) * fx + 0.5f); p[k] = (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v); }
#endif
                    }
                    if (lined) for (int xx = x; xx < xe; xx++) { float a = FG_LINE(xx); if (a > 0.f) fg_ring_px(row + xx * 4, a); }
                    x = xe - 1;
                    continue;
                }
                if (cl == 5) {
                    float shd = g->shadow[gi]; uint8_t *p = row + x * 4;
                    if (fg_sc_on) shd = 1.f - (1.f - shd) * fg_sc_fade(rx + x + 0.5f, ry + y + 0.5f);   /* lab 2 t128 */
                    p[0] = (uint8_t)(p[0] * shd + 0.5f); p[1] = (uint8_t)(p[1] * shd + 0.5f); p[2] = (uint8_t)(p[2] * shd + 0.5f);
                    continue;
                }
                if (cl == 2) {
                    float d = g->d[gi], qx = x + 0.5f + g->nx[gi] * d, qy = y + 0.5f + g->ny[gi] * d, o[4];
                    fg_bilinear(fg_face_g, gw, gh, qx * gs - 0.5f, qy * gs - 0.5f, o);
                    if (lined) { float a = FG_LINE(x); for (int k = 0; k < 3; k++) o[k] *= 1.f - a; }
                    fg_put(row + x * 4, o, ri, bi);
                    continue;
                }
            }
            const float dark = lined ? FG_LINE(x) : 0.f;
            float S = g->S[gi], nx = g->nx[gi], ny = g->ny[gi], d = g->d[gi];
            float b0f[4]; const float *b0 = b0f;
            if (fast) { const uint8_t *q = fg_snap + i * 4; b0f[0] = q[ri] * (1.f / 255); b0f[1] = q[1] * (1.f / 255); b0f[2] = q[bi] * (1.f / 255); b0f[3] = q[3] * (1.f / 255); }
            else b0 = fg_sharp + i * 4;
#define FG_SHARP_TAP(u, v, o) do { if (fast) fg_bilinear_u8(fg_snap, rw, rh, incap ? fg_cap_u(u) : (u), incap ? fg_cap_v(v) : (v), ri, bi, (o)); else fg_bilinear(fg_sharp, rw, rh, incap ? fg_cap_u(u) : (u), incap ? fg_cap_v(v) : (v), (o)); } while (0)
            float out[4] = {b0[0], b0[1], b0[2], b0[3]};
            float lx = x + 0.5f, ly = y + 0.5f;   /* region-local pixel centre */
            const int incap = x >= fg_cap_lx && x < fg_cap_hx && y >= fg_cap_ly && y < fg_cap_hy;   /* r15: only pixels of the backdrop rect read mirrored taps; the margin outside keeps the capture */
            if (S < 0.5f) {
                float qx = lx + nx * d, qy = ly + ny * d;
                float c[4];
                fg_bilinear(G, gw, gh, qx * gs - 0.5f, qy * gs - 0.5f, c);
                if (B) { float soft[4]; fg_bilinear(B, gw, gh, lx * gs - 0.5f, ly * gs - 0.5f, soft); fg_fill_in(&fill, soft, c); }   /* read where the pixel is, not through the lens */
                if (xr) { float *q = xr->refr + i * 4; q[0] = c[0]; q[1] = c[1]; q[2] = c[2]; q[3] = 1.f; }
                fg_face(&fp, c, g->round[gi] > 0);
                for (int k = 0; k < 3; k++) c[k] *= 1.f - dark;
                if (xr) { float *q = xr->face + i * 4; q[0] = c[0]; q[1] = c[1]; q[2] = c[2]; q[3] = 1.f; }
                float ring = g->ring[gi];
                if (s->highlight && t->native_highlight >= 0.5f && (ring > 0 || g->rim[gi] > 0)) {
                    float ka = g->rim[gi], fa = ring, a = fminf(1.f, ka + fa);
                    float base[3] = {c[0], c[1], c[2]};
                    for (int k = 0; k < 3; k++) {
                        /* The SDF effect emits a mask into vibrantColorMatrix. Its colour is the matrix of the
                         * backdrop, not a white additive lobe (native vibrant_color_matrix shader). */
                        float v = s->sdfm ? s->M[k * 5] * base[0] + s->M[k * 5 + 1] * base[1] + s->M[k * 5 + 2] * base[2] + s->M[k * 5 + 4] : 1.f;
                        v = fminf(1.f, fmaxf(0.f, v));
                        c[k] = base[k] * (1.f - a) + v * (s->lights[0].color[k] * ka + s->lights[1].color[k] * fa);
                        if (xr) xr->hl[i * 4 + k] = v * (s->lights[0].color[k] * ka + s->lights[1].color[k] * fa);
                    }
                    if (xr) xr->hl[i * 4 + 3] = a;
                } else if (ring > 0 || g->rim[gi] > 0) {
                    float add = g->rim[gi], rc[4];
                    FG_SHARP_TAP(lx + nx * 1.5f * kpt - 0.5f, ly + ny * 1.5f * kpt - 0.5f, rc);
                    for (int k = 0; k < 3; k++) { float v = c[k] + add + ring * rc[k]; c[k] = v > 1 ? 1 : v; }
                    if (xr) { for (int k = 0; k < 3; k++) xr->hl[i * 4 + k] = fminf(1.f, add + ring * rc[k]); xr->hl[i * 4 + 3] = 1.f; }   /* legacy additive rim */
                }
                if (xr) { float *q = xr->rim + i * 4; q[0] = c[0]; q[1] = c[1]; q[2] = c[2]; q[3] = 1.f; }
                float a = g->a[gi];
                float o[4] = {b0[0], b0[1], b0[2], b0[3]};
                if (S > -0.5f) FG_SHARP_TAP(lx + nx * outer - 0.5f, ly + ny * outer - 0.5f, o);
                if (lined) for (int k = 0; k < 3; k++) o[k] *= 1.f - dark * line.out;
                for (int k = 0; k < 3; k++) out[k] = c[k] * a + o[k] * (1 - a);
                if (xr) { float *q = xr->edge + i * 4; q[0] = out[0]; q[1] = out[1]; q[2] = out[2]; q[3] = 1.f; }
            } else if (d > 0) {
                FG_SHARP_TAP(lx + nx * d - 0.5f, ly + ny * d - 0.5f, out);
                out[3] = b0[3];
                if (xr) { float *q = xr->refr + i * 4; q[0] = out[0]; q[1] = out[1]; q[2] = out[2]; q[3] = 1.f; memcpy(xr->edge + i * 4, q, 4 * sizeof(float)); }
            }
            if (lined && !(S < 0.5f)) for (int k = 0; k < 3; k++) out[k] *= 1.f - dark * line.out;
            float shd = g->shadow[gi];
            if (shd != 1.f && fg_sc_on) shd = 1.f - (1.f - shd) * fg_sc_fade(rx + x + 0.5f, ry + y + 0.5f);   /* lab 2 t128 */
            if (shd != 1.f) for (int k = 0; k < 3; k++) out[k] *= shd;
            fg_put(row + x * 4, out, ri, bi);
        }
        if (st->cache) memcpy(st->cache + (size_t)y * rw * 4, row, (size_t)rw * 4);
        if (xr) for (int x = 0; x < rw; x++) {
            float *q = xr->out + ((size_t)y * rw + x) * 4;
            q[0] = row[x * 4 + ri] * (1.f / 255); q[1] = row[x * 4 + 1] * (1.f / 255); q[2] = row[x * 4 + bi] * (1.f / 255); q[3] = row[x * 4 + 3] * (1.f / 255);
        }
    }
#undef FG_SHARP_TAP
#undef FG_LINE
    st->last_hash = full; st->cache_w = rw; st->cache_h = rh; st->cache_x = rx; st->cache_y = ry;
    fg_shadow_ring(dst, stride, dx0, dy0, dw, dh, s, t, st, rx, ry, rw, rh);   /* lab 2 t128: after the region, which it never touches */
    double t3 = fg_ms();
    if (stats) { stats->capture_ms = t1 - t0; stats->blur_ms = t2 - tg; stats->shade_ms = t3 - t2 + (tg - t1); }
}

/* ---- progressive header blur (variableBlur) ---- */
static float *fg_vb[4], *fg_vbt;
static size_t fg_vb_cap;

void fg_vblur(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh,
              float x, float y, float w, float h, float sigma_max, float mask_start, fg_stats *stats) {
    double t0 = fg_ms();
    int rx = (int)floorf(x), ry = (int)floorf(y), rx1 = (int)ceilf(x + w), ry1 = (int)ceilf(y + h);
    if (rx < dx0) rx = dx0; if (ry < dy0) ry = dy0; if (rx1 > dx0 + dw) rx1 = dx0 + dw; if (ry1 > dy0 + dh) ry1 = dy0 + dh;
    int rw = rx1 - rx, rh = ry1 - ry;
    if (rw < 2 || rh < 2 || sigma_max <= 0.05f) return;
    size_t n = (size_t)rw * rh;
    if (n * 4 > fg_vb_cap) {
        for (int k = 0; k < 4; k++) { free(fg_vb[k]); fg_vb[k] = malloc(n * 4 * sizeof(float)); }
        free(fg_vbt); fg_vbt = malloc(n * 4 * sizeof(float));
        fg_vb_cap = n * 4;
        for (int k = 0; k < 4; k++) if (!fg_vb[k]) fg_vb_cap = 0;
        if (!fg_vbt) fg_vb_cap = 0;
    }
    if (!fg_vb_cap) return;
    for (int yy = 0; yy < rh; yy++) {
        const uint8_t *row = dst + (ptrdiff_t)(ry - dy0 + yy) * stride + (ptrdiff_t)(rx - dx0) * 4;
        float *o = fg_vb[0] + (size_t)yy * rw * 4;
        for (int xx = 0; xx < rw * 4; xx++) o[xx] = row[xx] * (1.f / 255);
    }
    for (int k = 1; k < 4; k++) {
        memcpy(fg_vb[k], fg_vb[0], n * 4 * sizeof(float));
        fg_blur(fg_vb[k], fg_vbt, rw, rh, sigma_max * k / 3.f);
    }
    for (int yy = 0; yy < rh; yy++) {
        float t = (ry + yy + 0.5f - y) / h;           /* 0 at the top edge, 1 at the bottom */
        float m;
        if (t <= mask_start) m = 1.f;
        else { float u = (t - mask_start) / (1.f - mask_start); if (u > 1) u = 1; m = 1.f - u * u * (3.f - 2.f * u); }
        float lv = m * 3.f; int k0 = (int)floorf(lv); if (k0 > 2) k0 = 2; float f = lv - k0;
        const float *a = fg_vb[k0] + (size_t)yy * rw * 4, *b = fg_vb[k0 + 1] + (size_t)yy * rw * 4;
        uint8_t *row = dst + (ptrdiff_t)(ry - dy0 + yy) * stride + (ptrdiff_t)(rx - dx0) * 4;
        for (int xx = 0; xx < rw * 4; xx++) {
            if ((xx & 3) == 3) continue;
            int v = (int)lrintf((a[xx] * (1 - f) + b[xx] * f) * 255);
            row[xx] = (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v);
        }
    }
    if (stats) { stats->region_px = rw * rh; stats->blur_ms = fg_ms() - t0; }
}

/* ---- QuartzCore gaussianBlur (lab 2 t138) ---- */
static float *fg_gb, *fg_gbt; static size_t fg_gb_cap;
void fg_gauss_rect(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh, int x, int y, int w, int h, float sigma, const float *m) {
    int x0 = x > dx0 ? x : dx0, y0 = y > dy0 ? y : dy0, x1 = x + w < dx0 + dw ? x + w : dx0 + dw, y1 = y + h < dy0 + dh ? y + h : dy0 + dh;
    int rw = x1 - x0, rh = y1 - y0;
    if (rw < 1 || rh < 1) return;
    size_t n = (size_t)rw * rh * 4;
    if (n > fg_gb_cap) {
        free(fg_gb); free(fg_gbt); fg_gb = malloc(n * sizeof(float)); fg_gbt = malloc(n * sizeof(float));
        fg_gb_cap = fg_gb && fg_gbt ? n : 0;
        if (!fg_gb_cap) return;
    }
    for (int yy = 0; yy < rh; yy++) {   /* BGRA bytes -> RGBA floats */
        const uint8_t *p = dst + (ptrdiff_t)(y0 - dy0 + yy) * stride + (ptrdiff_t)(x0 - dx0) * 4; float *o = fg_gb + (size_t)yy * rw * 4;
        for (int xx = 0; xx < rw; xx++, p += 4, o += 4) { o[0] = p[2] * (1.f / 255); o[1] = p[1] * (1.f / 255); o[2] = p[0] * (1.f / 255); o[3] = p[3] * (1.f / 255); }
    }
    fg_blur(fg_gb, fg_gbt, rw, rh, sigma);
    for (int yy = 0; yy < rh; yy++) {
        uint8_t *p = dst + (ptrdiff_t)(y0 - dy0 + yy) * stride + (ptrdiff_t)(x0 - dx0) * 4; const float *c = fg_gb + (size_t)yy * rw * 4;
        for (int xx = 0; xx < rw; xx++, p += 4, c += 4) {
            float o[4] = {c[0], c[1], c[2], c[3]};
            if (m) for (int k = 0; k < 4; k++) o[k] = m[k * 5] * c[0] + m[k * 5 + 1] * c[1] + m[k * 5 + 2] * c[2] + m[k * 5 + 3] * c[3] + m[k * 5 + 4] * c[3];
            if (o[3] < 0) o[3] = 0; if (o[3] > 1) o[3] = 1;
            for (int k = 0; k < 3; k++) { if (o[k] < 0) o[k] = 0; if (o[k] > o[3]) o[k] = o[3]; }
            p[2] = (uint8_t)lrintf(o[0] * 255); p[1] = (uint8_t)lrintf(o[1] * 255); p[0] = (uint8_t)lrintf(o[2] * 255); p[3] = (uint8_t)lrintf(o[3] * 255);
        }
    }
}

/* ---- tab-bar selected lens (spec §4 item 8; phase C): inside the capsule x,y,w,h the destination (the tab bar
 * glass already drawn, B around it) is blurred (gaussian sigma) and lifted by the lens colorMatrix
 * rgb' = Y + sat (rgb - Y) + bias (premultiplied: bias * a); 1 px AA edge. Reads and writes dst in place. ---- */
static float *fg_ln, *fg_lnt; static size_t fg_ln_cap;
void fg_lens(uint8_t *dst, ptrdiff_t stride, int dx0, int dy0, int dw, int dh,
             float x, float y, float w, float h, float sigma, float sat, float bias, fg_stats *stats) {
    double t0 = fg_ms();
    int m = (int)ceilf(3 * sigma) + 1;
    int rx = (int)floorf(x) - m, ry = (int)floorf(y) - m, rx1 = (int)ceilf(x + w) + m, ry1 = (int)ceilf(y + h) + m;
    if (rx < dx0) rx = dx0; if (ry < dy0) ry = dy0; if (rx1 > dx0 + dw) rx1 = dx0 + dw; if (ry1 > dy0 + dh) ry1 = dy0 + dh;
    int rw = rx1 - rx, rh = ry1 - ry;
    if (rw < 4 || rh < 4 || w < 2 || h < 2) return;
    size_t n = (size_t)rw * rh * 4;
    if (n > fg_ln_cap) {
        free(fg_ln); free(fg_lnt); fg_ln = malloc(n * sizeof(float)); fg_lnt = malloc(n * sizeof(float));
        fg_ln_cap = fg_ln && fg_lnt ? n : 0;
    }
    if (!fg_ln_cap) return;
    for (int yy = 0; yy < rh; yy++) {
        const uint8_t *row = dst + (ptrdiff_t)(ry - dy0 + yy) * stride + (ptrdiff_t)(rx - dx0) * 4;
        float *o = fg_ln + (size_t)yy * rw * 4;
        for (int xx = 0; xx < rw * 4; xx++) o[xx] = row[xx] * (1.f / 255);
    }
    fg_blur(fg_ln, fg_lnt, rw, rh, sigma);
    for (int yy = 0; yy < rh; yy++) {
        uint8_t *row = dst + (ptrdiff_t)(ry - dy0 + yy) * stride + (ptrdiff_t)(rx - dx0) * 4;
        const float *b = fg_ln + (size_t)yy * rw * 4;
        for (int xx = 0; xx < rw; xx++) {
            float nx, ny, d = fg_capsule(rx + xx + 0.5f, ry + yy + 0.5f, x, y, w, h, &nx, &ny);
            float cov = 0.5f - d; if (cov <= 0) continue; if (cov > 1) cov = 1;
            const float *p = b + xx * 4; float a = p[3];
            float Y = 0.2126f * p[0] + 0.7152f * p[1] + 0.0722f * p[2];
            for (int c = 0; c < 3; c++) {
                float v = Y + sat * (p[c] - Y) + bias * a; if (v < 0) v = 0; if (v > a) v = a;
                float o = row[xx * 4 + c] * (1 - cov) + v * 255 * cov;
                row[xx * 4 + c] = (uint8_t)(o < 0 ? 0 : o > 255 ? 255 : lrintf(o));
            }
        }
    }
    if (stats) { stats->region_px = rw * rh; stats->blur_ms = fg_ms() - t0; }
}
