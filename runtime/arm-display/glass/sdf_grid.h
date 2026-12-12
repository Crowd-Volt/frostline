/* np1 2a: the shape of a contents-mode CASDFElementLayer, carried from the app to DisplayHost as a distance grid.
 *
 * SwiftUI draws some glass shapes (the popover background with its arrow, `.glassEffect(in:)` shapes) as an SDF image: the
 * element layer's `mode` is "contents", its contents is a CGImage whose first channel v maps to the signed distance
 * d = contentsZeroValueDistance + (contentsOneValueDistance - contentsZeroValueDistance) * v (points, < 0 inside; MEASURED
 * S17-YOLO's model picker: 1260 x 1704 RGBA half floats at 3x, zero 34.46, one -175, the zero line exactly on the popover and
 * its arrow). The hint line has only a rect and corner radii, so before this the shape was drawn as a capsule over the padded
 * element box: its 210 pt end arcs cut each popover corner by about 41 x 46 pt (the "chamfered corners" on every plain launch).
 *
 * glass_hint.m samples the distance onto a grid (about 2 pt apart, in 1/8 pt) and writes it once per image to
 * /Users/runner/tmp/frostline-glass-sdf-<id>.bin (else /private/tmp), id = FNV-1a 64 of the file, and adds " sdf=<id>" to the
 * shape's S line. glass_ca.c reads the file (no symlink, regular, size from the header, id re-checked) and glass_cpu.c samples it
 * for that shape instead of the capsule. Pure C, no Darwin call: unit-tested on the host (canon/stack/runner/tests/test_glass_sdf_grid.py).
 *
 * File: "FGSD", u16 version 1, u16 0, u32 gw, u32 gh, f32 ew, f32 eh (the element's size in points), then gw * gh int16 distances
 * in 1/8 pt, row-major, row 0 = the element's top edge, column 0 = its left edge; grid point (i, j) is at (i ew / (gw - 1),
 * j eh / (gh - 1)) points. All little-endian. */
#ifndef FROSTLINE_GLASS_SDF_GRID_H
#define FROSTLINE_GLASS_SDF_GRID_H
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define FG_GRID_HEADER 24
#define FG_GRID_MAX_DIM 1024
#define FG_GRID_MAX_POINTS 262144   /* 512 KiB of distances */
#define FG_GRID_MAX_BYTES (FG_GRID_HEADER + 2 * FG_GRID_MAX_POINTS)
#define FG_GRID_UNIT 8.f            /* int16 units per point */

typedef struct fg_grid { uint64_t id; int gw, gh; float ew, eh; int16_t *d; } fg_grid;

static inline uint64_t fg_grid_hash(const void *p, size_t n) {
    const uint8_t *b = (const uint8_t *)p; uint64_t h = 1469598103934665603ull;
    for (size_t i = 0; i < n; i++) { h ^= b[i]; h *= 1099511628211ull; }
    return h;
}
static inline uint32_t fg_grid_u32(const uint8_t *b) { return (uint32_t)b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 | (uint32_t)b[3] << 24; }
static inline float fg_grid_f32(const uint8_t *b) { uint32_t u = fg_grid_u32(b); float f; memcpy(&f, &u, 4); return f; }

/* Reads a whole file's bytes. 0 = ok (g->d allocated, free with fg_grid_free); < 0 = refused, g untouched. want: the id the hint
 * named; a file whose bytes do not hash to it is refused. FNV-1a catches a stale, torn or accidental file; it is not tamper-proof
 * (an app can craft a collision) and nothing authorizes on it: a grid only shapes glass in the naming app's own frame. */
static inline int fg_grid_parse(const uint8_t *b, size_t n, uint64_t want, fg_grid *g) {
    if (!b || n < FG_GRID_HEADER || n > FG_GRID_MAX_BYTES) return -1;
    if (memcmp(b, "FGSD", 4) || b[4] != 1 || b[5] || b[6] || b[7]) return -2;
    uint32_t gw = fg_grid_u32(b + 8), gh = fg_grid_u32(b + 12);
    if (gw < 2 || gh < 2 || gw > FG_GRID_MAX_DIM || gh > FG_GRID_MAX_DIM || (uint64_t)gw * gh > FG_GRID_MAX_POINTS) return -3;
    if (n != FG_GRID_HEADER + 2 * (size_t)gw * gh) return -4;
    float ew = fg_grid_f32(b + 16), eh = fg_grid_f32(b + 20);
    if (!(ew > 0.5f && ew < 10000.f && eh > 0.5f && eh < 10000.f)) return -5;
    if (fg_grid_hash(b, n) != want) return -6;
    int16_t *d = (int16_t *)malloc(2 * (size_t)gw * gh);
    if (!d) return -7;
    for (size_t i = 0; i < (size_t)gw * gh; i++) d[i] = (int16_t)(uint16_t)(b[FG_GRID_HEADER + 2 * i] | b[FG_GRID_HEADER + 2 * i + 1] << 8);
    g->id = want; g->gw = (int)gw; g->gh = (int)gh; g->ew = ew; g->eh = eh; g->d = d;
    return 0;
}
static inline void fg_grid_free(fg_grid *g) { free(g->d); memset(g, 0, sizeof(*g)); }

/* The signed distance in points at (ux, uy) points from the element's top-left corner: bilinear inside the grid; outside it,
 * the edge value plus the distance to the grid box (the box is the padded element, so this is only the far shadow margin). */
static inline float fg_grid_at(const fg_grid *g, float ux, float uy) {
    float cx = fminf(fmaxf(ux, 0.f), g->ew), cy = fminf(fmaxf(uy, 0.f), g->eh);
    float out = hypotf(ux - cx, uy - cy);
    float fx = cx / g->ew * (float)(g->gw - 1), fy = cy / g->eh * (float)(g->gh - 1);
    int i = (int)fx, j = (int)fy;
    if (i > g->gw - 2) i = g->gw - 2;
    if (j > g->gh - 2) j = g->gh - 2;
    float tx = fx - (float)i, ty = fy - (float)j;
    const int16_t *r0 = g->d + (size_t)j * g->gw + i, *r1 = r0 + g->gw;
    float a = r0[0] + (r0[1] - r0[0]) * tx, c = r1[0] + (r1[1] - r1[0]) * tx;
    return (a + (c - a) * ty) / FG_GRID_UNIT + out;
}

/* fg_shape_sdf for a grid shape drawn over the rect (x, y, w, h) in destination units (y_up: destination rows run bottom-up, so
 * the element's top edge is at y + h). Returns the distance in destination units and the outward normal (the distance
 * gradient). */
static inline float fg_grid_sdf(const fg_grid *g, float px, float py, float x, float y, float w, float h, int y_up, float *nx, float *ny) {
    float kx = w / g->ew, ky = h / g->eh;
    if (!(kx > 0) || !(ky > 0)) { *nx = 0; *ny = 1; return 1e9f; }
    float ux = (px - x) / kx, uy = y_up ? (y + h - py) / ky : (py - y) / ky;
    float e = 0.5f * fminf(g->ew / (float)(g->gw - 1), g->eh / (float)(g->gh - 1));
    float d = fg_grid_at(g, ux, uy);
    float gx = fg_grid_at(g, ux + e, uy) - fg_grid_at(g, ux - e, uy);
    float gy = fg_grid_at(g, ux, uy + e) - fg_grid_at(g, ux, uy - e);
    if (y_up) gy = -gy;
    float l = sqrtf(gx * gx + gy * gy);
    if (l > 1e-6f) { *nx = gx / l; *ny = gy / l; } else { *nx = 0; *ny = 1; }
    return d * 0.5f * (kx + ky);
}
#endif
