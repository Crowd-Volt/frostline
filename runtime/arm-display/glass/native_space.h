/* glass-artifact (11-23): which pixel space a glass pass of a native render (`look --native --scale N`, N = 2 or 3) is drawn in.
 * Pure C, no Darwin call: unit-tested on the host (canon/stack/runner/tests/test_glass_native_space.py).
 *
 * glass_ca.c is handed `in` = backdrop scale x N px per point for the pass's input. Its output is normally in that same space. A
 * backdrop UIKit or SwiftUI keeps below 1 (0.5: a presenting screen's bars while a sheet is up, a morphing GlassEffectContainer)
 * can be handed the render's own root surface instead (N px per point, about screen x N).
 *   - in > 1 (0.5 at N = 3, lab 2 t134): drawn in the render's space at N (FG_SPACE_RENDER). Other sizes are left to the
 *     caller's "not in its space" check.
 *   - in == 1 (0.5 at N = 2): this case used to look like an ordinary 1x pass. The glass was shaded at 1 px per point into the
 *     2x root, so every glass landed at half its position and size, anchored at the top-left corner. MEASURED: DJ's chat with its
 *     tray sheet up showed a dark capsule over the left half of a message bubble (the composer) plus a disc and a pill beside
 *     the clock (the back button, the title pill). Ice Cubes' Add Account sheet showed a 22 px disc at 181,40 (its nav button at
 *     362,80). Neither appears in 1x frames or at N = 3. Now: an output that is the input's space (screen sized) is
 *     FG_SPACE_INPUT as before; a render-space output is drawn there at N like t134 (FG_SPACE_RENDER), or left plain
 *     (FG_SPACE_SKIP) when the native glass is off or the output fits neither space.
 *   - in < 1 and 1x frames (N = 1): FG_SPACE_INPUT; glass_ca.c's own k and native-subscale rules apply. */
#ifndef FROSTLINE_GLASS_NATIVE_SPACE_H
#define FROSTLINE_GLASS_NATIVE_SPACE_H

enum { FG_SPACE_INPUT = 0, FG_SPACE_RENDER = 1, FG_SPACE_SKIP = 2 };

/* in: the input's px per point (offsets[0] x N); n: the render's N; off: native glass switched off (FROSTLINE_GLASS_NATIVE=0);
 * dw, dh: the output's size in px; sw, sh: the screen in points */
static inline int fg_native_space(float in, int n, int off, int dw, int dh, int sw, int sh) {
    if (n <= 1 || in < 0.99f) return FG_SPACE_INPUT;
    float up = in > 1.01f ? in : 1.f;
    int render = n > up + 0.01f && dw > sw * up + 16 && dw <= sw * n + 16 && dh <= sh * n + 16;
    if (up > 1.f) return render ? FG_SPACE_RENDER : FG_SPACE_INPUT;
    if (dw <= sw + 16 && dh <= sh + 16) return FG_SPACE_INPUT;
    return render && !off ? FG_SPACE_RENDER : FG_SPACE_SKIP;
}

/* parityfix-B r4: 1 when a blur filter's output (dx, dy, dw x dh) is an intermediate of its own over the capture (sx, sy,
 * sw x sh): inside it, each edge at most 2 px in (MEASURED: 280x74 captured, 278x72 out at 1 px in). A layer filter that
 * renders onto the surface its layer is drawn into (a screen-sized output holding the page) is not. */
static inline int fg_own_blur_output(int sx, int sy, int sw, int sh, int dx, int dy, int dw, int dh) {
    int l = dx - sx, t = dy - sy, r = sx + sw - (dx + dw), b = sy + sh - (dy + dh);
    return dw > 0 && dh > 0 && l >= 0 && l <= 2 && t >= 0 && t <= 2 && r >= 0 && r <= 2 && b >= 0 && b <= 2;
}

/* r14: 1 when the output surface already holds the page under the rect a native blur would redraw from its capture. A layer
 * filter (a SwiftUI .blur on a full-screen layer) renders onto the surface its layer is drawn into, with the page already in it;
 * the capture is the layer's own content, mostly transparent. Redrawing the output from that capture replaced the page with the
 * layer's transparent pixels: a black page (MEASURED r14, Damus 06-eula, radius 70, capture 1208x2625 at -1,-1, output
 * 1206x2622 at 0,0: 60 % of the capture is alpha 0, the output is opaque). A backdrop blur's output is an intermediate of its own:
 * empty, or the filter's earlier result over the same capture. Both rects are in px, rows `st` bytes apart, BGRA; the sampled
 * output pixels that are opaque where the capture is not are counted: more than 2 % means the page is there. */
static inline int fg_dest_holds_page(const unsigned char *dp, long dst, int dx0, int dy0, int dw, int dh,
                                     const unsigned char *sp, long sst, int sx, int sy, int sw, int sh) {
    long n = 0, held = 0;
    for (int y = 0; y < dh; y += 4) {
        int sy1 = y + dy0 - sy;
        if (sy1 < 0 || sy1 >= sh) continue;
        for (int x = 0; x < dw; x += 4) {
            int sx1 = x + dx0 - sx;
            if (sx1 < 0 || sx1 >= sw) continue;
            unsigned da = dp[(long)y * dst + (long)x * 4 + 3], sa = sp[(long)sy1 * sst + (long)sx1 * 4 + 3];
            n++;
            if (da >= 250 && sa + 64 <= da) held++;
        }
    }
    return n > 0 && held * 50 > n;
}

/* r14: 1 when a blur's output is most of the render's top-level destination (tw x th px): a layer filter on a full-screen layer
 * draws onto the page; a card or button backdrop's output is a small rect. Checked without reading pixels, so a translucent
 * layer (an overlay at alpha 0.8, a scrim) that fg_dest_holds_page's per-pixel rule would pass is still left to CA. */
static inline int fg_output_is_page(int dw, int dh, int tw, int th) {
    return tw > 0 && th > 0 && (long)dw * dh * 2 > (long)tw * th;
}

#endif
