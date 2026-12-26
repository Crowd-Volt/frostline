/* glass_tool: offline driver for glass_cpu.c (calibration + benchmark). RGBA8 straight files, top-down rows.
 *   glass_tool render IN.rgba W H OUT.rgba [opts] --shape x,y,w,h [--shape ...]
 *   glass_tool bench [N [PX]]   seven-shape screen_geometry.h screen (spec §4.1), reuse defeated, per-stage ms
 * opts: --corner TL,TR,BL,BR,CONT (after a --shape; phase I rounded rect) --hh H --sat S --nofill --tint --L luma(0..1, fixed) --sigma --inner --outer --rim --rimband --rimcolor --shadow
 */
#include "../screen_geometry.h"
#include "glass_cpu.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint8_t *readf(const char *p, size_t n) {
    FILE *f = fopen(p, "rb"); if (!f) { perror(p); exit(1); }
    uint8_t *b = malloc(n); if (fread(b, 1, n, f) != n) { fprintf(stderr, "short %s\n", p); exit(1); }
    fclose(f); return b;
}

static void opts(int argc, char **argv, int i, fg_shape *s, fg_tuning *t, float *Lfix) {
    for (; i < argc; i++) {
        const char *a = argv[i];
#define F(name, dst) if (!strcmp(a, name) && i + 1 < argc) { dst = (float)atof(argv[++i]); continue; }
        F("--hh", s->hh) F("--sat", s->saturation) F("--L", *Lfix) F("--inner", t->inner_scale)
        F("--outer", t->outer_scale) F("--rim", t->rim_intensity) F("--rimband", t->rim_band_pt)
        F("--rimcolor", t->rim_color_mix) F("--shadow", t->shadow_opacity)
        F("--px", fg_pxpt)   /* lab 2 t129: N px per point (shapes stay in points) */
        F("--blurk", t->blur_k) F("--cell", s->pm_cell)
        if (!strcmp(a, "--pm") && i + 1 < argc) {   /* black, white, saturation, fill r g b a, BlurRadius, RefractionOpacity, inner amount, inner height, tone, clamp */
            s->pm = 1;
            sscanf(argv[++i], "%f,%f,%f,%f,%f,%f,%f,%f,%f,%f,%f,%f,%f", &s->pm_black, &s->pm_white, &s->pm_sat, &s->pm_fill[0], &s->pm_fill[1], &s->pm_fill[2], &s->pm_fill[3],
                   &s->pm_blur, &s->pm_refr, &s->pm_in_amt, &s->pm_in_h, &s->pm_tone, &s->pm_clamp);
            continue;
        }
        if (!strcmp(a, "--ramp") && i + 1 < argc) { sscanf(argv[++i], "%f,%f,%f,%f", &s->pm_bo0, &s->pm_bo1, &s->pm_bd0, &s->pm_bd1); continue; }
        if (!strcmp(a, "--nofill")) { s->fill_alpha = 0; continue; }
        if (!strcmp(a, "--tint")) { s->tinted = 1; continue; }
        if (!strcmp(a, "--corner") && i + 1 < argc && s->n > 0) {   /* phase I: tl,tr,bl,br,cont for the last --shape */
            float *r = s->cr[s->n - 1]; int ct = 0;
            sscanf(argv[++i], "%f,%f,%f,%f,%d", &r[0], &r[1], &r[2], &r[3], &ct);
            s->ccont[s->n - 1] = (unsigned char)ct; continue;
        }
        if (!strcmp(a, "--shape") && i + 1 < argc && s->n < FG_MAX_SHAPES) {
            sscanf(argv[++i], "%f,%f,%f,%f", &s->x[s->n], &s->y[s->n], &s->w[s->n], &s->h[s->n]); s->n++; continue;
        }
        fprintf(stderr, "unknown option %s\n", a); exit(2);
    }
}

int main(int argc, char **argv) {
    fg_shape s; memset(&s, 0, sizeof(s)); s.saturation = 1; s.fill_alpha = 1;
    fg_tuning t; fg_default_tuning(&t);
    float Lfix = -1;
    if (argc >= 6 && !strcmp(argv[1], "render")) {
        int W = atoi(argv[3]), H = atoi(argv[4]);
        uint8_t *img = readf(argv[2], (size_t)W * H * 4);
        opts(argc, argv, 6, &s, &t, &Lfix);
        if (s.hh <= 0) { float m = 1e9f; for (int i = 0; i < s.n; i++) { float v = s.w[i] < s.h[i] ? s.w[i] : s.h[i]; if (v < m) m = v; } s.hh = m; }
        fg_state st; memset(&st, 0, sizeof(st));
        if (Lfix >= 0) { st.used = 1; st.L_cur = st.L_target = Lfix; st.last_luma_ns = 1; st.last_ease_ns = 1; }
        fg_stats stats;
        fg_render(img, (ptrdiff_t)W * 4, 0, 0, W, H, &s, &t, &st, Lfix >= 0 ? 2 : 1000000000ull, &stats);
        FILE *f = fopen(argv[5], "wb"); fwrite(img, 1, (size_t)W * H * 4, f); fclose(f);
        printf("L=%.4f region=%d capture=%.3f blur=%.3f shade=%.3f\n", st.L_cur, stats.region_px, stats.capture_ms, stats.blur_ms, stats.shade_ms);
        return 0;
    }
    int bench_static = argc >= 2 && !strcmp(argv[1], "bench-static");  /* unchanged backdrop: reuse path */
    if (argc >= 2 && (!strcmp(argv[1], "bench") || bench_static)) {
        int N = argc > 2 ? atoi(argv[2]) : 200, W = FL_SCREEN_PX_W, H = FL_SCREEN_PX_H;
        if (argc > 3) { fg_pxpt = (float)atof(argv[3]); W = (int)(W * fg_pxpt); H = (int)(H * fg_pxpt); }   /* lab 2 t129: bench N PX */
        uint8_t *img = malloc((size_t)W * H * 4);
        for (int i = 0; i < W * H; i++) { img[i * 4] = (uint8_t)(i * 7); img[i * 4 + 1] = (uint8_t)(i * 13 >> 3); img[i * 4 + 2] = (uint8_t)(i >> 5); img[i * 4 + 3] = 255; }
        /* seven shapes at the Mac reference positions (402 pt, layer dump): event discs 2x43 at y 70, search
         * 205x38 + 2x38 below the 62 pt inset, tab platter 290x62 + search 62x62 at y 791 */
        fg_shape sh[5]; memset(sh, 0, sizeof(sh));
        float sp[5][9] = {{1, 16, 70, 43, 43}, {1, 343, 70, 43, 43}, {3, 12, 122, 38, 38, 58, 122, 205, 38}, {1, 270, 122, 38, 38}, {2, 21, 791, 290, 62, 319, 791, 62, 62}};
        for (int k = 0; k < 5; k++) {
            sh[k].n = (int)sp[k][0] > 2 ? 2 : (int)sp[k][0]; sh[k].saturation = k == 4 ? 1.3f : 1.f; sh[k].fill_alpha = k == 4 ? 0 : 1;
            for (int j = 0; j < sh[k].n; j++) { sh[k].x[j] = sp[k][1 + 4 * j]; sh[k].y[j] = sp[k][2 + 4 * j]; sh[k].w[j] = sp[k][3 + 4 * j]; sh[k].h[j] = sp[k][4 + 4 * j]; }
            sh[k].hh = sh[k].h[0] < sh[k].w[0] ? sh[k].h[0] : sh[k].w[0];
            sh[k].tinted = k < 2;
        }
        /* search: three separate glass groups (back disc, pill, map disc) */
        sh[2].n = 1; fg_shape pill = sh[2]; pill.x[0] = 58; pill.w[0] = 205;
        fg_shape all[6] = {sh[0], sh[1], sh[2], pill, sh[3], sh[4]};
        fg_state st[6]; memset(st, 0, sizeof(st));
        double cap = 0, blur = 0, shade = 0; int px = 0;
        uint8_t *pristine = malloc((size_t)W * H * 4); memcpy(pristine, img, (size_t)W * H * 4);
        double restore = 0;
        struct timespec a, b; clock_gettime(CLOCK_MONOTONIC, &a);
        for (int it = 0; it < N; it++) {
            if (!bench_static) img[(it % 1000) * 4] ^= 1; /* defeat reuse */
            else { /* CA recomposites B under the glass every frame: restore it (time excluded below) */
                struct timespec r0, r1; clock_gettime(CLOCK_MONOTONIC, &r0);
                memcpy(img, pristine, (size_t)W * H * 4);
                clock_gettime(CLOCK_MONOTONIC, &r1); restore += (r1.tv_sec - r0.tv_sec) * 1e3 + (r1.tv_nsec - r0.tv_nsec) / 1e6;
            }
            for (int k = 0; k < 6; k++) {
                fg_stats s2; uint8_t *frame = img;
                if (!bench_static) for (int y = 0; y < H; y++) frame[(y * W + (it % W)) * 4 + 1] ^= 1;
                fg_render(frame, (ptrdiff_t)W * 4, 0, 0, W, H, &all[k], &t, &st[k], bench_static ? 1000000000ull : (uint64_t)it * 16666667ull, &s2);
                cap += s2.capture_ms; blur += s2.blur_ms; shade += s2.shade_ms; if (it == 0) px += s2.region_px;
            }
        }
        clock_gettime(CLOCK_MONOTONIC, &b);
        double total = (b.tv_sec - a.tv_sec) * 1e3 + (b.tv_nsec - a.tv_nsec) / 1e6 - restore;
        int reused = 0; for (int k = 0; k < 6; k++) reused += st[k].cache != NULL;
        printf("%s reused_states=%d ", bench_static ? "static" : "dynamic", reused);
        printf("bench frames=%d glass_px=%d per-frame ms: capture=%.3f blur=%.3f shade=%.3f total(wall)=%.3f\n",
               N, px, cap / N, blur / N, shade / N, total / N);
        return 0;
    }
    fprintf(stderr, "usage: glass_tool render|bench ...\n");
    return 2;
}
