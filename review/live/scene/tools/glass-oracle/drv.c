/* glass-oracle: fg_render (runtime/arm-display/glass/glass_cpu.c) on an RGBA8 image, every input from a params file (glass-oracle.mjs
 * writes it). drv PARAMS IN.rgba OUT.rgba */
#include "glass_cpu.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int main(int argc, char **argv) {
    if (argc < 4) { fprintf(stderr, "drv PARAMS IN.rgba OUT.rgba\n"); return 2; }
    fg_shape s; memset(&s, 0, sizeof s); s.saturation = 1; s.fill_alpha = 1;
    fg_tuning t; fg_default_tuning(&t); t.bgra = 0;
    int W = 0, H = 0; float L = 0, k = 1, tint_op = 0, Mt[20] = {0}; int tint = 0;
    FILE *f = fopen(argv[1], "r"); char key[64];
    while (fscanf(f, "%63s", key) == 1) {
#define RD(x) do { if (fscanf(f, "%f", &(x)) != 1) return 3; } while (0)
        if (!strcmp(key, "size")) { if (fscanf(f, "%d %d", &W, &H) != 2) return 3; }
        else if (!strcmp(key, "L")) RD(L);
        else if (!strcmp(key, "k")) RD(k);
        else if (!strcmp(key, "shape")) { int i = s.n++; float c; RD(s.x[i]); RD(s.y[i]); RD(s.w[i]); RD(s.h[i]); for (int j = 0; j < 4; j++) RD(s.cr[i][j]); RD(c); s.ccont[i] = c > 0.5f; }
        else if (!strcmp(key, "hh")) RD(s.hh);
        else if (!strcmp(key, "flat")) { float v; RD(v); s.flat = v > 0.5f; }
        else if (!strcmp(key, "smooth")) RD(s.smooth);
        else if (!strcmp(key, "pm")) { s.pm = 1; RD(s.pm_black); RD(s.pm_white); RD(s.pm_sat); for (int j = 0; j < 4; j++) RD(s.pm_fill[j]);
            RD(s.pm_blur); RD(s.pm_refr); RD(s.pm_in_amt); RD(s.pm_in_h); RD(s.pm_shadow); RD(s.pm_shadow_r); RD(s.pm_tone); RD(s.pm_clamp); }
        else if (!strcmp(key, "hl")) { s.highlight = 1; RD(s.highlight_curvature);
            for (int j = 0; j < 2; j++) { fg_highlight *h = &s.lights[j]; for (int c = 0; c < 4; c++) RD(h->color[c]);
                RD(h->height); RD(h->angle); RD(h->spread); RD(h->amount); RD(h->height_scale); RD(h->height_offset); RD(h->spread_scale); RD(h->spread_offset); } }
        else if (!strcmp(key, "M")) { s.sdfm = 1; for (int j = 0; j < 20; j++) RD(s.M[j]); }
        else if (!strcmp(key, "tint")) { tint = 1; RD(tint_op); for (int j = 0; j < 20; j++) RD(Mt[j]); }
        else if (!strcmp(key, "cap")) { s.cap = 1; RD(s.capx); RD(s.capy); RD(s.capw); RD(s.caph); }
        else { fprintf(stderr, "unknown %s\n", key); return 3; }
    }
    fclose(f);
    size_t n = (size_t)W * H * 4; unsigned char *img = malloc(n);
    f = fopen(argv[2], "rb"); if (fread(img, 1, n, f) != n) return 4; fclose(f);
    fg_screen_w = W; fg_screen_h = H;
    fg_pxpt = k;
    fg_state st; memset(&st, 0, sizeof st); st.used = 1; st.L_cur = st.L_target = st.L_pending = L; st.last_luma_ns = 1; st.last_ease_ns = 1;
    fg_cpu_freeze = 1;   /* hold the luma at L */
    fg_stats stats; fg_render(img, (ptrdiff_t)W * 4, 0, 0, W, H, &s, &t, &st, 2, &stats);
    if (tint) fg_tint_over(img, (ptrdiff_t)W * 4, 0, 0, W, H, &s, Mt, tint_op, &stats);   /* glass_ca.c: the tint over the glass */
    f = fopen(argv[3], "wb"); fwrite(img, 1, n, f); fclose(f);
    printf("region=%d\n", stats.region_px);
    return 0;
}
